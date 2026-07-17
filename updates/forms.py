from django import forms

from .models import ClientDistribution, StatusThreshold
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
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["green_max_days"].label = "Зеленый до дней"
        self.fields["green_max_days"].help_text = "До этого количества дней обновление считается актуальным."
        self.fields["yellow_max_days"].label = "Желтый до дней"
        self.fields["yellow_max_days"].help_text = "Последний день статуса «Внимание»."
        self.fields["orange_max_days"].label = "Оранжевый до дней"
        self.fields["orange_max_days"].help_text = "Последний день статуса «Требуется связаться»."
        self.fields["archive_after_days"].label = "Архивировать через дней"
        self.fields["archive_after_days"].help_text = "Применяется к клиентам, исчезнувшим из полного Excel, и старым XML без найденного клиента."
        self.fields["regularity_analysis_days"].label = "Период анализа регулярности"
        self.fields["regularity_analysis_days"].help_text = "За сколько последних дней анализировать историю обновлений."
        self.fields["regularity_allowed_gap_days"].label = "Допустимый перерыв между обновлениями"
        self.fields["regularity_allowed_gap_days"].help_text = "Можно оставить пустым, тогда используется зеленый порог."
        self.fields["regularity_exceedance_limit"].label = "Сколько превышений считать нерегулярностью"
        self.fields["regularity_exceedance_limit"].help_text = "Минимальное количество превышений нормы для оценки «нерегулярно»."

    def clean(self):
        cleaned = super().clean()
        green = cleaned.get("green_max_days")
        yellow = cleaned.get("yellow_max_days")
        orange = cleaned.get("orange_max_days")
        archive_after = cleaned.get("archive_after_days")
        analysis_days = cleaned.get("regularity_analysis_days")
        allowed_gap = cleaned.get("regularity_allowed_gap_days")
        exceedance_limit = cleaned.get("regularity_exceedance_limit")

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
        ]
        widgets = {
            "installation_date": forms.DateInput(attrs={"type": "date"}),
            "payed_till": forms.DateInput(attrs={"type": "date"}),
        }

    def clean_distr_no(self):
        raw_value = self.cleaned_data["distr_no"]
        self._raw_distr_no_input = str(raw_value).strip()
        normalized = normalize_distribution_no(raw_value)
        if not normalized:
            raise forms.ValidationError("Distr no. должен состоять из цифр.")
        return normalized

    def clean(self):
        cleaned = super().clean()
        normalized = cleaned.get("distr_no")
        if cleaned.get("clear_manual_override"):
            normalized = self.instance.excel_distr_no
            if not normalized:
                raise forms.ValidationError("Нельзя отменить ручной номер: номер из Excel отсутствует.")
            cleaned["distr_no"] = normalized

        if normalized:
            conflicts = ClientDistribution.objects.filter(distr_no=normalized)
            if self.instance.pk:
                conflicts = conflicts.exclude(pk=self.instance.pk)
            if conflicts.exists():
                other = conflicts.order_by("id").first()
                raise forms.ValidationError(
                    f"Distr no. {normalized} уже принадлежит другой записи: {other.client_title or 'без названия'}."
                )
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
        if commit:
            distribution.save()
            self.save_m2m()
        return distribution
