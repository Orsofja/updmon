import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.core.exceptions import ValidationError as CoreValidationError
from django.db.models import Q
from django.utils import timezone
from django.utils.html import escape, strip_tags

from .email_preparation import html_to_plain_text, sanitize_html, validate_template_variables
from .models import ClientDistribution, CuratorAccount, EmailChannel, EmailTemplate, OutgoingEmail, StatusThreshold, UpdateDigest, UpdatePackage
from .update_packages import package_date_from_token


BLOCK_HTML_RE = re.compile(r"<\s*(p|h[1-6]|ul|ol|li|br)\b", re.I)


def preserve_plain_text_linebreaks_as_html(value: str) -> str:
    html = (value or "").strip()
    html = re.sub(r"<\s*div[^>]*>\s*<\s*br\s*/?\s*>\s*</\s*div\s*>", "<p><br></p>", html, flags=re.I)
    html = re.sub(r"<\s*div[^>]*>", "<p>", html, flags=re.I)
    html = re.sub(r"</\s*div\s*>", "</p>", html, flags=re.I)
    if not html or BLOCK_HTML_RE.search(html):
        return html
    text = strip_tags(html)
    if "\n" not in text and "\r" not in text:
        return html
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    paragraphs = []
    for paragraph in re.split(r"\n{2,}", normalized):
        lines = [escape(line) for line in paragraph.split("\n")]
        paragraphs.append(f"<p>{'<br>'.join(lines)}</p>")
    return "".join(paragraphs)


from .excel_importer import excel_distribution_numbers
from .utils import normalize_distribution_no


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"multiple": True}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            return [single_file_clean(item, initial) for item in data]
        return [single_file_clean(data, initial)]


class ExcelImportForm(forms.Form):
    mode = forms.ChoiceField(
        label="Режим импорта",
        choices=[("full", "Полный актуальный список"), ("partial", "Частичное обновление")],
    )
    file = forms.FileField(label="Excel-файл")


class XmlImportForm(forms.Form):
    files = MultipleFileField(label="XML-файлы")


class UpdatePackageUploadForm(forms.Form):
    files = MultipleFileField(label="Файлы комплекта")
    package_date = forms.DateField(label="Дата комплекта", input_formats=["%Y-%m-%d"], widget=forms.DateInput(attrs={"type": "date"}))
    activate = forms.BooleanField(label="Сделать активным комплектом", required=False)
    override_reason = forms.CharField(label="Причина административного подтверждения", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean_package_date(self):
        value = self.cleaned_data["package_date"]
        try:
            package_date_from_token(f"{value.month:02d}{value.day:02d}", value.year)
        except CoreValidationError as exc:
            raise forms.ValidationError(exc.messages)
        return value


class ArchiveDistributionForm(forms.Form):
    reason = forms.ChoiceField(
        label="Причина архивирования",
        choices=[
            ("verbal_refusal", "Клиент отказался от сопровождения"),
            ("non_payment", "Отключён за неуплату"),
            ("other", "Другая причина"),
        ],
    )
    note = forms.CharField(label="Комментарий", required=False, widget=forms.Textarea(attrs={"rows": 3}))


class LinkPlaceholderDistributionForm(forms.Form):
    source_distribution = forms.ModelChoiceField(
        label="Клиент, которому принадлежит этот Distr no.",
        queryset=ClientDistribution.objects.none(),
        empty_label="Выберите клиента",
    )

    def __init__(self, *args, placeholder: ClientDistribution | None = None, query: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        queryset = ClientDistribution.objects.exclude(is_placeholder=True).exclude(state=ClientDistribution.RecordState.ARCHIVED)
        if placeholder and placeholder.pk:
            queryset = queryset.exclude(pk=placeholder.pk)
        query = (query or "").strip()
        if query:
            queryset = queryset.filter(
                Q(client_title__icontains=query)
                | Q(distr_no__icontains=query)
                | Q(contact_name__icontains=query)
                | Q(email__icontains=query)
            )
        self.fields["source_distribution"].queryset = queryset.order_by("client_title", "distr_no", "id")


class StaffUserCreationForm(UserCreationForm):
    curator_code = forms.ChoiceField(label="Куратор", required=False)

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ("username", "first_name", "last_name", "email", "is_staff", "is_active")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = "Логин"
        self.fields["first_name"].label = "Имя"
        self.fields["last_name"].label = "Фамилия"
        self.fields["email"].label = "E-mail"
        self.fields["is_staff"].label = "Права администратора"
        self.fields["is_staff"].help_text = "Разрешает управлять пользователями и открывать административные разделы."
        self.fields["is_active"].label = "Активен"
        self.fields["is_active"].help_text = "Неактивный пользователь не сможет войти в систему."
        self.fields["password1"].label = "Пароль"
        self.fields["password2"].label = "Подтверждение пароля"
        self.fields["is_active"].initial = True
        self.fields["curator_code"].choices = [("", "Не назначать")] + [
            (curator.code, f"{curator.code} — {curator.display_name}")
            for curator in CuratorAccount.objects.order_by("code")
        ]
        self.fields["curator_code"].help_text = "Если пользователь является куратором, выберите его код из Excel."

    def clean_curator_code(self):
        curator_code = self.cleaned_data.get("curator_code", "")
        if not curator_code:
            return ""
        try:
            curator = CuratorAccount.objects.select_related("user").get(code=curator_code)
        except CuratorAccount.DoesNotExist:
            raise forms.ValidationError("Выбранный куратор не найден.")
        if curator.user_id:
            raise forms.ValidationError(f"Куратор {curator.display_name} уже привязан к учётке {curator.user.username}.")
        return curator_code


class StaffPasswordChangeForm(SetPasswordForm):
    def __init__(self, user, *args, **kwargs):
        super().__init__(user, *args, **kwargs)
        self.fields["new_password1"].label = "Новый пароль"
        self.fields["new_password2"].label = "Подтверждение нового пароля"


class CuratorAccountForm(forms.ModelForm):
    class Meta:
        model = CuratorAccount
        fields = ("user", "work_email", "work_phone", "position", "email_signature", "warning_acknowledgement_reset_days")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        User = get_user_model()
        self.fields["user"].label = "Учётка пользователя"
        self.fields["user"].queryset = User.objects.filter(is_active=True).order_by("username")
        self.fields["user"].required = False
        self.fields["user"].empty_label = "Не назначена"
        self.fields["work_email"].label = "Рабочий e-mail"
        self.fields["work_phone"].label = "Рабочий телефон"
        self.fields["position"].label = "Должность"
        self.fields["email_signature"].label = "Подпись для писем"
        self.fields["email_signature"].widget.attrs["rows"] = 4
        self.fields["warning_acknowledgement_reset_days"].label = "Снимать «Предупреждён» через дней"
        self.fields["warning_acknowledgement_reset_days"].help_text = "После свежего XML по этому клиенту отметка снимается только если прошло не меньше этого срока. По умолчанию 7 дней."
        self.fields["warning_acknowledgement_reset_days"].required = False

    def clean_warning_acknowledgement_reset_days(self):
        value = self.cleaned_data.get("warning_acknowledgement_reset_days")
        if value in (None, ""):
            return self.instance.warning_acknowledgement_reset_days or 7
        return value


class CuratorPreferencesForm(forms.ModelForm):
    class Meta:
        model = CuratorAccount
        fields = ("warning_acknowledgement_reset_days",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warning_acknowledgement_reset_days"].label = "Снимать «Предупреждён» через дней"
        self.fields["warning_acknowledgement_reset_days"].help_text = "Настройка действует только для ваших клиентов. После свежего XML отметка снимается не сразу, а после указанного срока."


class EmailPreparationForm(forms.Form):
    prepare_token = forms.CharField(widget=forms.HiddenInput, required=False)
    distributions = forms.CharField(widget=forms.HiddenInput)
    selected_emails = forms.MultipleChoiceField(label="Адреса", required=True, widget=forms.CheckboxSelectMultiple)
    template = forms.ModelChoiceField(label="Шаблон", queryset=EmailTemplate.objects.none())
    channel = forms.ModelChoiceField(label="Канал", queryset=EmailChannel.objects.none())
    digest = forms.ModelChoiceField(label="Обзор обновления", queryset=UpdateDigest.objects.none(), required=False, empty_label="Без обзора")
    package = forms.ModelChoiceField(label="Комплект пополнения", queryset=UpdatePackage.objects.none(), required=False, empty_label="Без вложения")
    manual_update_reason = forms.CharField(label="Причина раннего выбора файлового шаблона", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, email_choices=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        email_choices = email_choices or []
        self.fields["selected_emails"].choices = [
            (item["value"], item["label"]) if isinstance(item, dict) else (item, item)
            for item in email_choices
        ]
        template_queryset = EmailTemplate.objects.filter(is_active=True, versions__isnull=False).distinct()
        if user is not None and not user.is_staff and not user.is_superuser:
            template_queryset = template_queryset.filter(staff_only=False)
        self.fields["template"].queryset = template_queryset.order_by("kind", "name")
        self.fields["template"].label_from_instance = lambda template: (
            f"{template.name} · v{template.versions.order_by('-version_number').first().version_number}"
            if template.versions.order_by("-version_number").first()
            else template.name
        )
        self.fields["channel"].queryset = EmailChannel.objects.filter(is_active=True).order_by("name")
        self.fields["digest"].queryset = UpdateDigest.objects.filter(status=UpdateDigest.DigestStatus.ACTIVE, versions__isnull=False).distinct().order_by("-updated_at")
        self.fields["digest"].label_from_instance = lambda digest: (
            f"{digest.title} · v{digest.versions.order_by('-version_number').first().version_number}"
            if digest.versions.order_by("-version_number").first()
            else digest.title
        )
        self.fields["package"].queryset = UpdatePackage.objects.filter(status=UpdatePackage.PackageStatus.ACTIVE, email_usable=True).order_by("-valid_from", "-id")
        def template_label(template):
            version = template.versions.order_by("-version_number").first()
            version_label = f"v{version.version_number}" if version else "без версии"
            return f"{template.name} - {template.get_kind_display()} - {version_label}"

        def digest_label(digest):
            version = digest.versions.order_by("-version_number").first()
            version_label = f"v{version.version_number}" if version else "без версии"
            period = f" - {digest.update_period}" if digest.update_period else ""
            return f"{digest.title}{period} - {version_label}"

        self.fields["template"].label_from_instance = template_label
        self.fields["digest"].label_from_instance = digest_label
        self.fields["package"].label_from_instance = lambda package: f"{package.title} - {package.valid_from:%d.%m.%Y} - {package.zip_size} байт"

    def clean_distributions(self):
        value = self.cleaned_data["distributions"]
        ids = []
        for item in value.split(","):
            item = item.strip()
            if item:
                try:
                    ids.append(int(item))
                except ValueError as exc:
                    raise forms.ValidationError("Некорректный список клиентов.") from exc
        if not ids:
            raise forms.ValidationError("Не выбраны клиенты.")
        return ids

    def clean(self):
        cleaned = super().clean()
        template = cleaned.get("template")
        selected_emails = cleaned.get("selected_emails") or []
        if len(selected_emails) != len({email.lower() for email in selected_emails}):
            self.add_error("selected_emails", "В подготовке есть повторяющиеся адреса.")
        if template:
            version = template.versions.order_by("-version_number").first()
            if version is None:
                self.add_error("template", "У шаблона нет опубликованной версии.")
                return cleaned
            try:
                validate_template_variables(version.subject, version.html_body, version.text_body)
            except forms.ValidationError as exc:
                self.add_error("template", exc)
        package = cleaned.get("package")
        if package and template:
            if template.kind != EmailTemplate.TemplateKind.MANUAL_UPDATE:
                self.add_error("package", "ZIP-комплект можно выбрать только для файлового шаблона ручного обновления.")
            sendability = package.sendability()
            if package.status != UpdatePackage.PackageStatus.ACTIVE or not package.email_usable or sendability == "blocked":
                self.add_error("package", "Этот комплект сейчас нельзя использовать во вложении.")
            elif sendability == "admin_confirmation_required" and not (package.admin_override_reason or cleaned.get("manual_update_reason")):
                self.add_error("manual_update_reason", "Комплект близок к предельному возрасту. Укажите причину осознанного выбора.")
        return cleaned


class EmailTemplateDraftForm(forms.ModelForm):
    auto_text = forms.BooleanField(
        label="Сформировать текстовую версию автоматически",
        required=False,
        initial=True,
        help_text="Обычно это безопаснее: текст будет собран из форматированного письма.",
    )

    class Meta:
        model = EmailTemplate
        fields = ("name", "kind", "subject", "html_body", "text_body", "is_active", "staff_only")
        widgets = {
            "html_body": forms.Textarea(attrs={"rows": 12, "data-editor-source": "html"}),
            "text_body": forms.Textarea(attrs={"rows": 8, "class": "template-textarea"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].label = "Название"
        self.fields["kind"].label = "Тип письма"
        self.fields["subject"].label = "Тема"
        self.fields["html_body"].label = "Текст письма"
        self.fields["text_body"].label = "Текстовая версия"
        self.fields["is_active"].label = "Активен для новых писем после публикации"
        self.fields["staff_only"].label = "Только для администраторов"
        self.fields["text_body"].required = False
        self.fields["html_body"].help_text = "Форматированный текст очищается перед сохранением."
        self.fields["text_body"].help_text = "Можно оставить автоматическую генерацию или поправить вручную."
        if self.instance and self.instance.pk:
            self.fields["auto_text"].initial = not bool(self.instance.text_body.strip())

    def clean_html_body(self):
        return sanitize_html(preserve_plain_text_linebreaks_as_html(self.cleaned_data.get("html_body", "")))

    def clean(self):
        cleaned = super().clean()
        html_body = cleaned.get("html_body", "")
        if cleaned.get("auto_text"):
            cleaned["text_body"] = html_to_plain_text(html_body)
        try:
            validate_template_variables(
                cleaned.get("subject", ""),
                html_body,
                cleaned.get("text_body", ""),
            )
        except forms.ValidationError as exc:
            raise forms.ValidationError(exc)
        if not html_body.strip():
            self.add_error("html_body", "Добавьте текст письма.")
        if not cleaned.get("text_body", "").strip():
            self.add_error("text_body", "Текстовая версия не должна быть пустой.")
        return cleaned


class UpdateDigestDraftForm(forms.ModelForm):
    auto_text = forms.BooleanField(
        label="Сформировать текстовую версию автоматически",
        required=False,
        initial=True,
        help_text="Текстовая версия будет собрана из очищенного форматированного обзора.",
    )

    class Meta:
        model = UpdateDigest
        fields = ("title", "update_period", "html_body", "text_body", "status")
        widgets = {
            "html_body": forms.Textarea(attrs={"rows": 14, "data-editor-source": "html"}),
            "text_body": forms.Textarea(attrs={"rows": 8}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["title"].label = "Внутренний заголовок"
        self.fields["update_period"].label = "Период обзора"
        self.fields["html_body"].label = "Содержание обзора"
        self.fields["text_body"].label = "Текстовая версия"
        self.fields["status"].label = "Состояние"
        self.fields["status"].choices = [
            (UpdateDigest.DigestStatus.DRAFT, "Черновик"),
            (UpdateDigest.DigestStatus.ACTIVE, "Готов к использованию"),
            (UpdateDigest.DigestStatus.ARCHIVED, "Архив"),
        ]
        self.fields["text_body"].required = False
        self.fields["update_period"].required = False
        self.fields["html_body"].help_text = "Форматированный обзор очищается перед сохранением."
        self.fields["text_body"].help_text = "Можно оставить автоматическую генерацию или поправить вручную."
        if self.instance and self.instance.pk:
            self.fields["auto_text"].initial = not bool(self.instance.text_body.strip())

    def clean_html_body(self):
        return sanitize_html(preserve_plain_text_linebreaks_as_html(self.cleaned_data.get("html_body", "")))

    def clean(self):
        cleaned = super().clean()
        html_body = cleaned.get("html_body", "")
        if cleaned.get("auto_text"):
            cleaned["text_body"] = html_to_plain_text(html_body)
        if not html_body.strip():
            self.add_error("html_body", "Добавьте содержание обзора.")
        if not cleaned.get("text_body", "").strip():
            self.add_error("text_body", "Текстовая версия не должна быть пустой.")
        return cleaned


class OutgoingEmailEditForm(forms.ModelForm):
    class Meta:
        model = OutgoingEmail
        fields = ("subject_snapshot", "html_body_snapshot", "text_body_snapshot")
        widgets = {
            "html_body_snapshot": forms.Textarea(attrs={"rows": 10}),
            "text_body_snapshot": forms.Textarea(attrs={"rows": 8}),
        }

    def clean(self):
        cleaned = super().clean()
        try:
            validate_template_variables(
                cleaned.get("subject_snapshot", ""),
                cleaned.get("html_body_snapshot", ""),
                cleaned.get("text_body_snapshot", ""),
            )
        except forms.ValidationError as exc:
            raise forms.ValidationError(exc)
        return cleaned


class StatusThresholdForm(forms.ModelForm):
    class Meta:
        model = StatusThreshold
        fields = [
            "green_max_days",
            "yellow_max_days",
            "orange_max_days",
            "archive_after_days",
            "regularity_analysis_days",
            "regularity_allowed_gap_days",
            "regularity_exceedance_limit",
            "docs_anomaly_large_increase",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["green_max_days"].label = "Зеленый до дней"
        self.fields["green_max_days"].help_text = "До этого количества дней обновление считается актуальным."
        self.fields["yellow_max_days"].label = "Желтый до дней"
        self.fields["yellow_max_days"].help_text = "Последний день статуса «Внимание»."
        self.fields["orange_max_days"].label = "Оранжевый до дней"
        self.fields["orange_max_days"].help_text = "Последний день статуса «Связаться»."
        self.fields["archive_after_days"].label = "Архивировать через дней"
        self.fields["archive_after_days"].help_text = "Применяется к клиентам, исчезнувшим из полного Excel, и старым XML без найденного клиента."
        self.fields["regularity_analysis_days"].label = "Период анализа регулярности"
        self.fields["regularity_analysis_days"].help_text = "За сколько последних дней анализировать историю обновлений."
        self.fields["regularity_allowed_gap_days"].label = "Допустимый перерыв между обновлениями"
        self.fields["regularity_allowed_gap_days"].help_text = "Можно оставить пустым, тогда используется зеленый порог."
        self.fields["regularity_exceedance_limit"].label = "Сколько превышений считать нерегулярностью"
        self.fields["regularity_exceedance_limit"].help_text = "Минимальное количество превышений нормы для оценки «нерегулярно»."
        self.fields["docs_anomaly_large_increase"].label = "Крупный прирост документов"
        self.fields["docs_anomaly_large_increase"].help_text = "Диагностический порог для блока аномалий документов. Не влияет на цветовой статус и регулярность."

    def clean(self):
        cleaned = super().clean()
        green = cleaned.get("green_max_days")
        yellow = cleaned.get("yellow_max_days")
        orange = cleaned.get("orange_max_days")
        archive_after = cleaned.get("archive_after_days")
        analysis_days = cleaned.get("regularity_analysis_days")
        allowed_gap = cleaned.get("regularity_allowed_gap_days")
        exceedance_limit = cleaned.get("regularity_exceedance_limit")
        docs_anomaly_large_increase = cleaned.get("docs_anomaly_large_increase")

        if green is not None and green <= 0:
            self.add_error("green_max_days", "Зеленый порог должен быть положительным.")
        if yellow is not None and yellow <= 0:
            self.add_error("yellow_max_days", "Желтый порог должен быть положительным.")
        if orange is not None and orange <= 0:
            self.add_error("orange_max_days", "Оранжевый порог должен быть положительным.")
        if green is not None and yellow is not None and green >= yellow:
            self.add_error("green_max_days", "Зеленый порог должен быть меньше желтого.")
            self.add_error("yellow_max_days", "Желтый порог должен быть больше зеленого.")
        if yellow is not None and orange is not None and yellow >= orange:
            self.add_error("yellow_max_days", "Желтый порог должен быть меньше оранжевого.")
            self.add_error("orange_max_days", "Оранжевый порог должен быть больше желтого.")
        if archive_after is not None and archive_after <= 0:
            self.add_error("archive_after_days", "Срок архивирования должен быть положительным.")
        if analysis_days is not None and analysis_days <= 0:
            self.add_error("regularity_analysis_days", "Период анализа должен быть положительным.")
        if allowed_gap is not None and allowed_gap <= 0:
            self.add_error("regularity_allowed_gap_days", "Допустимый перерыв должен быть положительным.")
        if exceedance_limit is not None and exceedance_limit < 1:
            self.add_error("regularity_exceedance_limit", "Количество превышений должно быть не меньше 1.")
        if docs_anomaly_large_increase is not None and docs_anomaly_large_increase <= 0:
            self.add_error("docs_anomaly_large_increase", "Порог крупного прироста должен быть положительным.")
        return cleaned


class ClientDistributionForm(forms.ModelForm):
    clear_manual_override = forms.BooleanField(label="Отменить ручной Distr no. и использовать номер из Excel", required=False)

    class Meta:
        model = ClientDistribution
        fields = [
            "distr_no",
            "client_title",
            "phone",
            "contact_name",
            "special",
            "curator_code",
            "curator_name",
            "email",
            "installation_date",
            "payed_till",
            "state",
            "installation_path",
            "installation_path_source",
            "installation_path_confirmed",
        ]
        widgets = {
            "installation_date": forms.DateInput(attrs={"type": "date"}),
            "payed_till": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["installation_path"].required = False
        self.fields["installation_path"].help_text = "Подтвержденный путь установки для файловых инструкций. Если пусто, используются технические данные XML."
        self.fields["installation_path_source"].required = False
        self.fields["installation_path_source"].help_text = "Например: XML, звонок клиенту, ручная проверка."
        self.fields["installation_path_confirmed"].required = False
        self.fields["installation_path_confirmed"].help_text = "Включайте только после проверки пути для конкретного Distr no."

    def clean_distr_no(self):
        raw_value = self.cleaned_data["distr_no"]
        self._raw_distr_no_input = str(raw_value).strip()
        self._distr_no_parts = excel_distribution_numbers(raw_value)
        if not self._distr_no_parts:
            raise forms.ValidationError("Distr no. должен состоять из цифр.")
        return self._distr_no_parts[0]

    def clean(self):
        cleaned = super().clean()
        normalized = cleaned.get("distr_no")
        if cleaned.get("clear_manual_override"):
            normalized = self.instance.excel_distr_no
            if not normalized:
                raise forms.ValidationError("Нельзя отменить ручной номер: номер из Excel отсутствует.")
            cleaned["distr_no"] = normalized

        distr_no_parts = getattr(self, "_distr_no_parts", [normalized] if normalized else [])
        primary_distr_no = distr_no_parts[0] if distr_no_parts else normalized
        for distr_no in distr_no_parts:
            conflicts = ClientDistribution.objects.filter(distr_no=distr_no)
            if self.instance.pk:
                conflicts = conflicts.exclude(pk=self.instance.pk)
            allowed_placeholder_conflict = conflicts.exists() and all(item.is_placeholder for item in conflicts)
            if conflicts.exists() and not allowed_placeholder_conflict:
                other = conflicts.order_by("id").first()
                raise forms.ValidationError(
                    f"Distr no. {distr_no} уже принадлежит другой записи: {other.client_title or 'без названия'}."
                )
        if cleaned.get("installation_path_confirmed") and not str(cleaned.get("installation_path") or "").strip():
            self.add_error("installation_path", "Укажите путь установки перед подтверждением.")
        return cleaned

    def save(self, commit=True):
        distribution = super().save(commit=False)
        normalized = self.cleaned_data["distr_no"]
        if self.cleaned_data.get("clear_manual_override"):
            distribution.manual_distr_no = ""
            distribution.distr_no = distribution.excel_distr_no
        else:
            distribution.distr_no = normalized
            if distribution.excel_distr_no and normalized != distribution.excel_distr_no:
                distribution.manual_distr_no = normalized
            elif not distribution.excel_distr_no:
                distribution.manual_distr_no = normalized
        if not distribution.excel_distr_no and not distribution.raw_distr_no:
            distribution.raw_distr_no = getattr(self, "_raw_distr_no_input", str(self.cleaned_data.get("distr_no", "")).strip())
        if len(getattr(self, "_distr_no_parts", [])) > 1:
            distribution.raw_distr_no = getattr(self, "_raw_distr_no_input", distribution.raw_distr_no)
        if self.cleaned_data.get("installation_path_confirmed"):
            if not distribution.installation_path_confirmed_at:
                distribution.installation_path_confirmed_at = timezone.now()
        else:
            distribution.installation_path_confirmed_at = None
        if commit:
            distribution.save()
            self.save_m2m()
        return distribution
