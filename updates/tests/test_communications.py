import tempfile
from io import StringIO
from html import escape
import hashlib
import json
import smtplib
import socket
import zipfile
from pathlib import Path
from datetime import time, timedelta
from uuid import uuid4
from unittest.mock import patch
from email import policy
from email.parser import BytesParser

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.settings import parse_email_allowlist
from updates.email_preparation import create_email_draft, parse_email_addresses, receive_path_for_distribution, render_template_text, sanitize_html
from updates.email_delivery import (
    NormalizedDeliveryEvent,
    is_email_suppressed,
    lift_email_suppression,
    process_brevo_delivery_event,
    process_delivery_event,
)
from updates import email_queue
from updates.email_queue import LOCMEM_OUTBOX, MailQueueError, build_mime_message, claim_next_queued_email, process_email, process_mail_queue_once, queue_confirmed_emails, retry_email
from updates.mail_control import get_mail_sending_state, set_mail_sending_mode
from updates.email_workflow import validate_email_status_transition
from updates.models import (
    ClientDistribution,
    CuratorAccount,
    EmailChannel,
    EmailDeliveryEvent,
    EmailPreparationBatch,
    EmailSendAttempt,
    EmailSuppression,
    EmailTemplate,
    EmailTemplateVersion,
    ImportBatch,
    MailSendingControl,
    OutgoingEmail,
    OutgoingEmailAttachment,
    OutgoingEmailRecipient,
    UserActionLog,
    UpdateDigest,
    UpdateDigestVersion,
    UpdateEvent,
    UpdatePackage,
    UpdatePackageFile,
    XmlImport,
)
from updates.update_packages import PackageValidationError, activate_package, create_attachment_snapshot, create_update_package_from_uploads, is_within_mb_limit, mb_to_bytes, package_date_from_token, revoke_package, sha256_file
from updates.webhooks import constant_time_equals, parse_basic_auth
from updates.views import scoped_current_distributions


TEST_SMTP_USERNAME = "smtp-user@example.test"
TEST_SMTP_PASSWORD_MARKER = "smtp-test-credential-marker"


class EmailAllowlistSettingsTests(TestCase):
    def test_parse_email_allowlist_accepts_comma_and_semicolon(self):
        parsed = parse_email_allowlist(" First@Example.TEST; second@example.test, third@example.test ; ")

        self.assertEqual(parsed, ["first@example.test", "second@example.test", "third@example.test"])


class FakeSMTPClient:
    instances = []
    behavior = "success"

    def __init__(self, config):
        self.config = config
        self.started_tls = False
        self.logged_in = False
        self.sent_messages = []
        self.quit_called = False
        type(self).instances.append(self)

    def starttls(self, context=None):
        self.started_tls = True
        if self.behavior == "tls_421":
            raise smtplib.SMTPResponseException(421, b"temporary tls problem")

    def login(self, username, password):
        self.logged_in = True
        if self.behavior == "auth":
            raise smtplib.SMTPAuthenticationError(535, f"auth failed {TEST_SMTP_PASSWORD_MARKER}".encode("ascii"))

    def send_message(self, message):
        self.sent_messages.append(message)
        if self.behavior == "smtp_450":
            raise smtplib.SMTPDataError(450, b"mailbox busy")
        if self.behavior == "smtp_550":
            raise smtplib.SMTPDataError(550, b"mailbox rejected")
        if self.behavior == "timeout":
            raise socket.timeout("timed out")
        if self.behavior == "unknown":
            raise smtplib.SMTPServerDisconnected("connection lost after DATA")
        return {}

    def quit(self):
        self.quit_called = True


class CommunicationModelTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="curator", password="password")
        self.other_user = get_user_model().objects.create_user(username="other", password="password")
        self.distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            curator_code="16",
            email="client@example.com",
        )
        self.channel = EmailChannel.objects.create(
            name="Brevo",
            env_prefix="BREVO",
            from_name="Baltikons",
            from_email="baltikon@baltikon.lv",
            reply_to_email="baltikon@baltikon.lv",
        )
        self.template = EmailTemplate.objects.create(
            name="Reminder",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Update reminder",
            html_body="<p>Hello</p>",
            text_body="Hello",
            created_by=self.user,
        )
        self.template_version = self.template.create_version(created_by=self.user)

    def make_email(self, **kwargs):
        defaults = {
            "distribution": self.distribution,
            "recipient_email": "CLIENT@example.com",
            "template_version": self.template_version,
            "channel": self.channel,
            "created_by": self.user,
            "subject_snapshot": "Update reminder",
            "html_body_snapshot": "<p>Hello</p>",
            "text_body_snapshot": "Hello",
            "from_name_snapshot": "Baltikons",
            "from_email_snapshot": "baltikon@baltikon.lv",
            "reply_to_email_snapshot": "baltikon@baltikon.lv",
            "curator_display_name_snapshot": "Inna",
            "curator_work_email_snapshot": "inna@example.com",
            "curator_work_phone_snapshot": "+371 20000000",
            "curator_position_snapshot": "Curator",
            "curator_signature_snapshot": "Inna",
        }
        defaults.update(kwargs)
        return OutgoingEmail.objects.create(**defaults)

    def test_email_lifecycle_requires_confirmed_before_queued(self):
        email = self.make_email()

        with self.assertRaises(ValidationError):
            email.transition_to(OutgoingEmail.Status.QUEUED, actor=self.user)

        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.user)
        email.transition_to(OutgoingEmail.Status.QUEUED, actor=self.user)

        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.QUEUED)
        self.assertIsNotNone(email.confirmed_at)
        self.assertIsNotNone(email.queued_at)

    def test_delivered_cannot_be_set_directly_without_submitted(self):
        email = self.make_email()

        with self.assertRaises(ValidationError):
            email.transition_to(OutgoingEmail.Status.DELIVERED, actor=self.user)

        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.user)
        email.transition_to(OutgoingEmail.Status.QUEUED, actor=self.user)

        with self.assertRaises(ValidationError):
            email.transition_to(OutgoingEmail.Status.DELIVERED, actor=self.user)

    def test_confirmed_snapshot_cannot_be_changed_silently(self):
        email = self.make_email()
        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.user)

        email.subject_snapshot = "Changed subject"

        with self.assertRaises(ValidationError):
            email.save()

    def test_unconfirmed_snapshot_can_be_edited(self):
        email = self.make_email()
        email.subject_snapshot = "Adjusted draft"
        email.save()

        email.refresh_from_db()
        self.assertEqual(email.subject_snapshot, "Adjusted draft")
        self.assertEqual(email.status, OutgoingEmail.Status.DRAFT)

    def test_one_email_has_only_one_recipient(self):
        email = self.make_email()
        OutgoingEmailRecipient.objects.create(email=email, address=email.recipient_email)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OutgoingEmailRecipient.objects.create(email=email, address=email.recipient_email)

    def test_recipient_record_must_match_email_snapshot(self):
        email = self.make_email()

        with self.assertRaises(ValidationError):
            OutgoingEmailRecipient.objects.create(email=email, address="other@example.com")

    def test_recipient_is_unique_inside_preparation_batch(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.user)
        self.make_email(preparation_batch=batch, recipient_email="same@example.com")

        with self.assertRaises(ValidationError):
            self.make_email(preparation_batch=batch, recipient_email="SAME@example.com")

    def test_same_recipient_allowed_in_different_batches(self):
        first = EmailPreparationBatch.objects.create(created_by=self.user)
        second = EmailPreparationBatch.objects.create(created_by=self.user)
        self.make_email(preparation_batch=first, recipient_email="same@example.com")
        email = self.make_email(preparation_batch=second, recipient_email="same@example.com")

        self.assertEqual(email.recipient_email, "same@example.com")

    def test_template_and_digest_versions_are_immutable_snapshots(self):
        first_version = self.template_version
        self.template.subject = "New subject"
        self.template.html_body = "<p>New</p>"
        self.template.text_body = "New"
        second_version = self.template.create_version(created_by=self.user)

        self.assertEqual(first_version.subject, "Update reminder")
        self.assertEqual(second_version.version_number, 2)
        self.assertEqual(second_version.subject, "New subject")

        digest = UpdateDigest.objects.create(
            title="July update",
            update_period="July 2026",
            html_body="<p>Digest</p>",
            text_body="Digest",
            created_by=self.user,
        )
        digest_v1 = digest.create_version(created_by=self.user)
        digest.title = "August update"
        digest_v2 = digest.create_version(created_by=self.user)

        self.assertEqual(digest_v1.title, "July update")
        self.assertEqual(digest_v2.version_number, 2)
        self.assertEqual(digest_v2.title, "August update")

    def test_email_channel_stores_only_env_prefix_not_secret_value(self):
        field_names = {field.name for field in EmailChannel._meta.fields}

        self.assertNotIn("password", field_names)
        self.assertNotIn("secret", field_names)
        self.assertNotIn("token", field_names)
        self.assertEqual(self.channel.env_keys["secret"], "BREVO_SMTP_PASSWORD")

        self.channel.env_prefix = "BREVO_PASSWORD"
        with self.assertRaises(ValidationError):
            self.channel.full_clean()

    def test_status_transition_validator_rejects_invalid_paths(self):
        with self.assertRaises(ValidationError):
            validate_email_status_transition("draft", "submitted")
        with self.assertRaises(ValidationError):
            validate_email_status_transition("confirmed", "delivered")

        validate_email_status_transition("submitted", "delivered")

    def test_send_attempts_are_separate_records(self):
        email = self.make_email()
        EmailSendAttempt.objects.create(
            email=email,
            attempt_number=1,
            status_before=OutgoingEmail.Status.SENDING,
            status_after=OutgoingEmail.Status.TEMPORARY_FAILED,
            sanitized_error="temporary smtp error",
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EmailSendAttempt.objects.create(
                    email=email,
                    attempt_number=1,
                    status_before=OutgoingEmail.Status.SENDING,
                    status_after=OutgoingEmail.Status.TEMPORARY_FAILED,
                )

    def test_update_package_rules_and_file_constraints(self):
        today = timezone.localdate()
        normal = UpdatePackage.objects.create(title="Normal", valid_from=today - timedelta(days=20))
        near_expiry = UpdatePackage.objects.create(title="Near", valid_from=today - timedelta(days=85))
        expired = UpdatePackage.objects.create(title="Expired", valid_from=today - timedelta(days=90))

        self.assertEqual(normal.sendability(today), "normal")
        self.assertEqual(near_expiry.sendability(today), "admin_confirmation_required")
        self.assertEqual(expired.sendability(today), "blocked")

        UpdatePackageFile.objects.create(package=normal, file_index=1, original_filename="one.dat")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                UpdatePackageFile.objects.create(package=normal, file_index=1, original_filename="duplicate.dat")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                UpdatePackageFile.objects.create(package=normal, file_index=5, original_filename="five.dat")

    def test_update_package_permission_is_not_automatic_for_staff(self):
        staff = get_user_model().objects.create_user(username="staff", password="password", is_staff=True)
        permission = Permission.objects.get(codename="manage_update_packages")

        self.assertFalse(staff.has_perm("updates.manage_update_packages"))

        staff.user_permissions.add(permission)
        for cache_name in ["_perm_cache", "_user_perm_cache", "_group_perm_cache"]:
            if hasattr(staff, cache_name):
                delattr(staff, cache_name)
        self.assertTrue(staff.has_perm("updates.manage_update_packages"))

    def test_curator_scope_cannot_be_expanded_by_request_parameters(self):
        own = ClientDistribution.objects.create(distr_no="1001", client_title="Own", curator_code="10")
        ClientDistribution.objects.create(distr_no="1002", client_title="Other", curator_code="16")
        CuratorAccount.objects.update_or_create(code="10", defaults={"display_name": "Tatjana", "user": self.user})

        scoped = scoped_current_distributions(self.user)

        self.assertQuerySetEqual(scoped.order_by("distr_no"), [own], transform=lambda item: item)

    def test_curator_contact_fields_are_separate_from_user_email(self):
        curator, _created = CuratorAccount.objects.update_or_create(
            code="16",
            defaults={
                "display_name": "Inna",
                "user": self.user,
                "work_email": "work@example.com",
                "work_phone": "+371 20000000",
                "position": "Consultant",
                "email_signature": "Inna Signature",
            },
        )

        self.assertEqual(curator.work_email, "work@example.com")
        self.assertEqual(curator.email_signature, "Inna Signature")


class CommunicationPreparationTests(TestCase):
    def setUp(self):
        self.curator_user = get_user_model().objects.create_user(username="inna", password="password")
        self.curator_user.user_permissions.add(Permission.objects.get(codename="prepare_email"))
        self.admin_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        self.own = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Own Client",
            curator_code="16",
            curator_name="Inna",
            email="Client@Example.com; second@example.com, bad-value\nSECOND@example.com",
        )
        self.other = ClientDistribution.objects.create(
            distr_no="1986",
            client_title="Other Client",
            curator_code="10",
            curator_name="Tatjana",
            email="other@example.com",
        )
        CuratorAccount.objects.update_or_create(
            code="16",
            defaults={
                "display_name": "Inna",
                "user": self.curator_user,
                "work_email": "inna@example.com",
                "work_phone": "+371 20000000",
                "position": "Consultant",
                "email_signature": "Inna Signature",
            },
        )
        self.channel = EmailChannel.objects.create(
            name="Preview channel",
            env_prefix="PREVIEW",
            is_active=True,
            from_name="Baltikons",
            from_email="baltikon@baltikon.lv",
            reply_to_email="baltikon@baltikon.lv",
        )
        self.template = EmailTemplate.objects.create(
            name="Soft reminder",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Update for {{ client_name }}",
            html_body="<p>Hello {{ client_name }}</p><script>alert(1)</script><a href=\"javascript:bad\">bad</a>",
            text_body="Hello {{ client_name }}",
        )
        self.template_version = self.template.create_version(created_by=self.admin_user)
        self.digest = UpdateDigest.objects.create(
            title="Digest",
            update_period="July",
            html_body="<p>Digest <strong>content</strong></p>",
            text_body="Digest content",
            status=UpdateDigest.DigestStatus.ACTIVE,
        )
        self.digest_version = self.digest.create_version(created_by=self.admin_user)

    def add_update_event(self, distribution, days_ago: int):
        event_date = timezone.localdate() - timedelta(days=days_ago)
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=distribution,
            source_filename=f"{distribution.distr_no}.xml",
            file_distr_no=distribution.distr_no,
            xml_distr_no=distribution.distr_no,
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        return UpdateEvent.objects.create(
            distr_no=distribution.distr_no,
            xml_import=xml_import,
            source_slot="u1",
            event_date=event_date,
            event_time=time(12, 0),
            sysdate=event_date,
            docs=100,
            kind="I",
            complect="mono",
        )

    def test_parse_multiple_addresses_normalizes_and_deduplicates(self):
        parsed = parse_email_addresses("A@EXAMPLE.COM; b@example.com, a@example.com\nbad @ nope")

        self.assertEqual(parsed["valid"], ["a@example.com", "b@example.com"])
        self.assertIn("bad", parsed["invalid"])
        self.assertIn("@", parsed["invalid"])

    def test_unknown_and_unsafe_template_constructs_are_rejected(self):
        with self.assertRaises(Exception):
            render_template_text("{{ user.password }}", {}, html=False)
        with self.assertRaises(Exception):
            render_template_text("{% debug %}", {}, html=True)
        with self.assertRaises(Exception):
            render_template_text("{{ DJANGO_SECRET_KEY }}", {}, html=False)

    def test_html_sanitizer_removes_active_content_and_dangerous_links(self):
        html = sanitize_html('<p onclick="bad()">Text</p><script>bad()</script><a href="javascript:bad()">link</a><a href="https://safe.example">safe</a>')

        self.assertIn("<p>Text</p>", html)
        self.assertNotIn("onclick", html)
        self.assertNotIn("script", html)
        self.assertNotIn("javascript", html)
        self.assertIn('href="https://safe.example"', html)

    def test_prepare_page_shows_valid_and_invalid_addresses(self):
        self.client.login(username="inna", password="password")
        response = self.client.get(reverse("communication_prepare"), {"distribution": self.own.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "client@example.com")
        self.assertContains(response, "second@example.com")
        self.assertContains(response, "bad-value")

    def test_distribution_list_has_accessible_personal_prepare_controls(self):
        self.add_update_event(self.own, 90)
        self.client.login(username="inna", password="password")
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'title="Подготовить письмо"')
        self.assertContains(response, "Подготовить письмо для")

    def test_distribution_list_bulk_controls_are_available_and_accessible(self):
        self.client.login(username="inna", password="password")
        response = self.client.get(reverse("distribution_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-select-filtered-distributions')
        self.assertContains(response, 'Выбрать или снять все доступные e-mail во всей текущей выборке')
        self.assertContains(response, 'data-select-page-distributions')
        self.assertContains(response, 'data-select-filtered-menu')
        self.assertContains(response, 'data-select-page-status="red"')
        self.assertContains(response, 'name="distribution_ids"')
        self.assertContains(response, 'name="selection_mode"')
        self.assertContains(response, 'data-email-source=')
        self.assertContains(response, "Client@Example.com")
        self.assertContains(response, "Копировать e-mail")
        self.assertNotContains(response, "<span>Письмо</span>", html=False)
        self.assertNotContains(response, "Последний способ")
        self.assertContains(response, "Отметить всю отобранную выборку")
        self.assertContains(response, "По статусу")
        self.assertContains(response, 'aria-label="Выбрать e-mail клиента Own Client для подготовки письма"')

    def test_curator_cannot_prepare_foreign_client_by_post(self):
        self.client.login(username="inna", password="password")
        response = self.client.post(reverse("communication_prepare"), {"distribution_ids": [self.other.pk]})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(OutgoingEmail.objects.count(), 0)

    def test_user_without_prepare_permission_cannot_bulk_select_recipients(self):
        user = get_user_model().objects.create_user(username="plain", password="password")
        self.client.login(username="plain", password="password")

        response = self.client.post(
            reverse("communication_prepare"),
            {"selection_mode": "filtered_all", "selection_query": ""},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(OutgoingEmail.objects.count(), 0)
        self.assertEqual(EmailSendAttempt.objects.count(), 0)

    def test_bulk_select_filtered_selection_spans_pagination_and_skips_missing_email(self):
        for index in range(30):
            ClientDistribution.objects.create(
                distr_no=f"7{index:04d}",
                client_title=f"Bulk Client {index:02d}",
                curator_code="16",
                curator_name="Inna",
                email=f"bulk{index}@example.com",
            )
        ClientDistribution.objects.create(
            distr_no="79999",
            client_title="Bulk Client No Email",
            curator_code="16",
            curator_name="Inna",
            email="",
        )
        self.client.login(username="inna", password="password")

        response = self.client.post(
            reverse("communication_prepare"),
            {"selection_mode": "filtered_all", "selection_query": "q=Bulk+Client"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Для подготовки выбрано записей с корректным e-mail: 30")
        self.assertContains(response, "Пропущено без пригодного e-mail: 1")
        self.assertContains(response, "bulk29@example.com")
        self.assertNotContains(response, "other@example.com")
        self.assertEqual(OutgoingEmail.objects.count(), 0)
        self.assertEqual(EmailSendAttempt.objects.count(), 0)

    def test_bulk_select_status_category_uses_existing_filtered_rows(self):
        orange = ClientDistribution.objects.create(
            distr_no="31001",
            client_title="Orange Client",
            curator_code="16",
            curator_name="Inna",
            email="orange@example.com",
        )
        ClientDistribution.objects.create(
            distr_no="31002",
            client_title="Fresh Client",
            curator_code="16",
            curator_name="Inna",
            email="fresh@example.com",
        )
        self.add_update_event(orange, 70)
        self.client.login(username="inna", password="password")

        response = self.client.post(
            reverse("communication_prepare"),
            {"selection_mode": "status", "selection_status": "orange", "selection_query": "q=Client"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "orange@example.com")
        self.assertNotContains(response, "fresh@example.com")
        self.assertEqual(OutgoingEmail.objects.count(), 0)

    def test_bulk_select_revalidates_curator_scope_on_server(self):
        ClientDistribution.objects.create(
            distr_no="32001",
            client_title="Scoped Own",
            curator_code="16",
            curator_name="Inna",
            email="scoped-own@example.com",
        )
        ClientDistribution.objects.create(
            distr_no="32002",
            client_title="Scoped Other",
            curator_code="10",
            curator_name="Tatjana",
            email="scoped-other@example.com",
        )
        self.client.login(username="inna", password="password")

        response = self.client.post(
            reverse("communication_prepare"),
            {"selection_mode": "filtered_all", "selection_query": "q=Scoped"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "scoped-own@example.com")
        self.assertNotContains(response, "scoped-other@example.com")

    def test_prepare_creates_one_draft_per_selected_unique_address(self):
        self.client.login(username="inna", password="password")
        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com", f"{self.own.pk}:second@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(OutgoingEmail.objects.count(), 2)
        self.assertEqual(set(OutgoingEmail.objects.values_list("recipient_email", flat=True)), {"client@example.com", "second@example.com"})
        self.assertTrue(OutgoingEmail.objects.filter(status=OutgoingEmail.Status.DRAFT).exists())

    def test_preview_sets_previewed_but_not_queued(self):
        self.client.login(username="inna", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = self.make_draft(batch=batch)

        response = self.client.get(reverse("communication_preview_batch", args=[batch.pk]))

        self.assertEqual(response.status_code, 200)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)
        self.assertIsNotNone(email.previewed_at)
        self.assertIsNone(email.queued_at)

    @override_settings(EMAIL_FROM_NAME="Baltikons", EMAIL_FROM_ADDRESS="baltikon@baltikon.lv", EMAIL_REPLY_TO="baltikon@baltikon.lv")
    def test_sender_headers_are_taken_from_server_configuration(self):
        self.channel.from_name = "Other"
        self.channel.from_email = "other@example.com"
        self.channel.reply_to_email = "reply@example.com"
        self.channel.save()
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)

        email = self.make_draft(batch=batch)

        self.assertEqual(email.from_name_snapshot, "Baltikons")
        self.assertEqual(email.from_email_snapshot, "baltikon@baltikon.lv")
        self.assertEqual(email.reply_to_email_snapshot, "baltikon@baltikon.lv")

    def test_confirm_requires_fresh_preview_fingerprint_and_does_not_queue(self):
        self.client.login(username="inna", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = self.make_draft(batch=batch)
        preview = self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        self.assertEqual(preview.status_code, 200)
        email.refresh_from_db()

        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": "stale"})
        self.assertEqual(response.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)

        from updates.email_preparation import preview_fingerprint

        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": preview_fingerprint(email)})
        self.assertEqual(response.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)
        self.assertIsNotNone(email.confirmed_at)
        self.assertIsNone(email.queued_at)

    def test_confirm_selected_previewed_emails_keeps_unselected_in_preview(self):
        self.client.login(username="inna", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        selected = self.make_draft(batch=batch, recipient_email="client@example.com")
        unselected = self.make_draft(batch=batch, recipient_email="second@example.com")
        preview = self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        self.assertEqual(preview.status_code, 200)
        selected.refresh_from_db()
        unselected.refresh_from_db()

        from updates.email_preparation import preview_fingerprint

        response = self.client.post(
            reverse("communication_confirm_batch", args=[batch.pk]),
            {
                "confirm_email_ids": [str(selected.pk)],
                f"fingerprint_{selected.pk}": preview_fingerprint(selected),
            },
        )

        self.assertEqual(response.status_code, 302)
        selected.refresh_from_db()
        unselected.refresh_from_db()
        self.assertEqual(selected.status, OutgoingEmail.Status.CONFIRMED)
        self.assertEqual(unselected.status, OutgoingEmail.Status.PREVIEWED)
        self.assertIsNone(selected.queued_at)
        self.assertIsNone(unselected.confirmed_at)

    def test_editing_previewed_email_requires_new_preview_before_confirmation(self):
        self.client.login(username="inna", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = self.make_draft(batch=batch)
        self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)

        response = self.client.post(
            reverse("communication_edit_email", args=[email.pk]),
            {
                "subject_snapshot": "Changed",
                "html_body_snapshot": "<p>Changed</p>",
                "text_body_snapshot": "Changed",
            },
        )

        self.assertEqual(response.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.DRAFT)

    def test_admin_can_prepare_any_portfolio(self):
        self.client.login(username="admin", password="password")
        response = self.client.get(reverse("communication_prepare"), {"distribution": self.other.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "other@example.com")

    def test_staff_only_template_is_not_available_to_curator(self):
        staff_template = EmailTemplate.objects.create(
            name="Staff only",
            kind=EmailTemplate.TemplateKind.FIRM_REMINDER,
            subject="Staff",
            html_body="<p>Staff</p>",
            text_body="Staff",
            staff_only=True,
        )
        staff_template.create_version(created_by=self.admin_user)
        self.client.login(username="inna", password="password")
        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com"],
                "template": staff_template.pk,
                "channel": self.channel.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(OutgoingEmail.objects.count(), 0)

    def test_unpublished_template_is_not_available_for_email_preparation(self):
        unpublished = EmailTemplate.objects.create(
            name="Unpublished",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Draft {{ client_name }}",
            html_body="<p>Draft</p>",
            text_body="Draft",
            is_active=True,
        )
        self.client.login(username="inna", password="password")

        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com"],
                "template": unpublished.pk,
                "channel": self.channel.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(OutgoingEmail.objects.count(), 0)

    def test_email_preparation_uses_latest_published_version_not_working_draft(self):
        self.template.subject = "Changed draft {{ client_name }}"
        self.template.html_body = "<p>Changed draft {{ client_name }}</p>"
        self.template.text_body = "Changed draft {{ client_name }}"
        self.template.save()
        self.client.login(username="inna", password="password")

        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        email = OutgoingEmail.objects.get()
        self.assertEqual(email.template_version_id, self.template_version.pk)
        self.assertEqual(email.subject_snapshot, "Update for Own Client")

    def test_inactive_template_with_published_version_is_not_available(self):
        inactive = EmailTemplate.objects.create(
            name="Inactive",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Inactive {{ client_name }}",
            html_body="<p>Inactive</p>",
            text_body="Inactive",
            is_active=False,
        )
        inactive.create_version(created_by=self.admin_user)
        self.client.login(username="inna", password="password")

        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com"],
                "template": inactive.pk,
                "channel": self.channel.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(OutgoingEmail.objects.count(), 0)

    def test_new_emails_use_new_published_version_while_old_email_keeps_old_snapshot(self):
        self.client.login(username="inna", password="password")
        first = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
            },
        )
        self.assertEqual(first.status_code, 302)
        old_email = OutgoingEmail.objects.get()
        old_subject = old_email.subject_snapshot

        self.template.subject = "New published {{ client_name }}"
        self.template.html_body = "<p>New published {{ client_name }}</p>"
        self.template.text_body = "New published {{ client_name }}"
        self.template.save()
        new_version = self.template.create_version(created_by=self.admin_user)
        second = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:second@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
            },
        )

        self.assertEqual(second.status_code, 302)
        old_email.refresh_from_db()
        new_email = OutgoingEmail.objects.exclude(pk=old_email.pk).get()
        self.assertEqual(old_email.subject_snapshot, old_subject)
        self.assertEqual(new_email.template_version_id, new_version.pk)
        self.assertEqual(new_email.subject_snapshot, "New published Own Client")

    def test_user_without_prepare_permission_cannot_prepare_or_edit(self):
        no_permission_user = get_user_model().objects.create_user(username="plain-curator", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=no_permission_user)
        email = self.make_draft(batch=batch)
        email.created_by = no_permission_user
        email.save(update_fields=["created_by"])
        CuratorAccount.objects.update_or_create(code="16", defaults={"display_name": "Plain", "user": no_permission_user})
        self.client.login(username="plain-curator", password="password")

        prepare = self.client.get(reverse("communication_prepare"), {"distribution": self.own.pk})
        edit = self.client.get(reverse("communication_edit_email", args=[email.pk]))
        confirm = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]))

        self.assertEqual(prepare.status_code, 403)
        self.assertEqual(edit.status_code, 403)
        self.assertEqual(confirm.status_code, 403)

    def test_soft_reminder_does_not_auto_attach_active_package_and_rejects_zip(self):
        package, _zip_path = self.make_synthetic_package()
        self.client.login(username="inna", password="password")

        page = self.client.get(reverse("communication_prepare"), {"distribution": self.own.pk})
        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
                "package": package.pk,
            },
        )

        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context["form"].initial.get("package"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(OutgoingEmail.objects.count(), 0)

    def test_manual_update_confirm_creates_immutable_zip_snapshot_without_queueing(self):
        manual_template = EmailTemplate.objects.create(
            name="Manual update",
            kind=EmailTemplate.TemplateKind.MANUAL_UPDATE,
            subject="Files for {{ client_name }}",
            html_body="<p>Files</p>",
            text_body="Files",
        )
        manual_version = manual_template.create_version(created_by=self.admin_user)
        package, _zip_path = self.make_synthetic_package()
        self.client.login(username="inna", password="password")
        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.own.pk),
                "selected_emails": [f"{self.own.pk}:client@example.com"],
                "template": manual_template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
                "package": package.pk,
                "manual_update_reason": "Synthetic E4C acceptance reason",
            },
        )
        self.assertEqual(response.status_code, 302)
        email = OutgoingEmail.objects.get(template_version=manual_version)
        preview = self.client.get(reverse("communication_preview_batch", args=[email.preparation_batch_id]))
        self.assertEqual(preview.status_code, 200)
        email.refresh_from_db()
        from updates.email_preparation import preview_fingerprint

        confirm = self.client.post(reverse("communication_confirm_batch", args=[email.preparation_batch_id]), {f"fingerprint_{email.pk}": preview_fingerprint(email)})

        self.assertEqual(confirm.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)
        self.assertIsNone(email.queued_at)
        attachment = email.attachment_snapshot
        self.assertEqual(attachment.package_id, package.pk)
        self.assertEqual(attachment.sha256, package.zip_sha256)
        self.assertEqual(attachment.size, package.zip_size)

    def test_cancelled_email_does_not_block_confirming_remaining_previewed_email(self):
        self.client.login(username="inna", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        first = self.make_draft(batch=batch)
        second = create_email_draft(
            distribution=self.own,
            recipient_email="second@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.curator_user,
            preparation_batch=batch,
        )
        self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        self.client.post(reverse("communication_cancel_email", args=[first.pk]))
        second.refresh_from_db()
        from updates.email_preparation import preview_fingerprint

        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{second.pk}": preview_fingerprint(second)})

        self.assertEqual(response.status_code, 302)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, OutgoingEmail.Status.CANCELLED)
        self.assertEqual(second.status, OutgoingEmail.Status.CONFIRMED)

    def test_stale_preview_after_new_template_version_blocks_confirmation(self):
        self.client.login(username="inna", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = self.make_draft(batch=batch)
        self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        email.refresh_from_db()
        from updates.email_preparation import preview_fingerprint

        old_fingerprint = preview_fingerprint(email)
        self.template.subject = "Newer {{ client_name }}"
        self.template.html_body = "<p>Newer</p>"
        self.template.text_body = "Newer"
        self.template.save()
        self.template.create_version(created_by=self.admin_user)

        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": old_fingerprint})

        self.assertEqual(response.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)

    @override_settings(EMAIL_FROM_NAME="Baltikons", EMAIL_FROM_ADDRESS="baltikon@baltikon.lv", EMAIL_REPLY_TO="baltikon@baltikon.lv")
    def test_fingerprint_blocks_confirmation_after_related_state_changes(self):
        scenarios = [
            "digest_version",
            "package_checksum",
            "recipient",
            "client",
            "from_address",
            "reply_to",
        ]

        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                OutgoingEmail.objects.all().delete()
                EmailPreparationBatch.objects.all().delete()
                UpdatePackage.objects.exclude(pk__isnull=True).delete()
                batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
                package = None
                template_version = self.template_version
                if scenario == "package_checksum":
                    package, _zip_path = self.make_synthetic_package()
                    manual_template = EmailTemplate.objects.create(
                        name=f"Manual update {uuid4().hex}",
                        kind=EmailTemplate.TemplateKind.MANUAL_UPDATE,
                        subject="Files for {{ client_name }}",
                        html_body="<p>Files</p>",
                        text_body="Files",
                    )
                    template_version = manual_template.create_version(created_by=self.admin_user)
                email = create_email_draft(
                    distribution=self.own,
                    recipient_email="client@example.com",
                    template_version=template_version,
                    digest_version=self.digest_version,
                    channel=self.channel,
                    package=package,
                    created_by=self.curator_user,
                    preparation_batch=batch,
                )
                self.client.login(username="inna", password="password")
                self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
                email.refresh_from_db()
                from updates.email_preparation import preview_fingerprint

                old_fingerprint = preview_fingerprint(email)
                if scenario == "digest_version":
                    self.digest.html_body = "<p>Updated digest</p>"
                    self.digest.text_body = "Updated digest"
                    self.digest.save()
                    self.digest.create_version(created_by=self.admin_user)
                elif scenario == "package_checksum":
                    package.zip_sha256 = hashlib.sha256(b"changed").hexdigest()
                    package.save(update_fields=["zip_sha256"])
                elif scenario == "recipient":
                    email.recipient_email = "changed@example.com"
                    email.save(update_fields=["recipient_email"])
                elif scenario == "client":
                    self.own.client_title = "Changed Client"
                    self.own.save(update_fields=["client_title"])
                elif scenario == "from_address":
                    with self.settings(EMAIL_FROM_ADDRESS="changed@example.com"):
                        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": old_fingerprint})
                        self.assertEqual(response.status_code, 302)
                        email.refresh_from_db()
                        self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)
                        continue
                elif scenario == "reply_to":
                    with self.settings(EMAIL_REPLY_TO="changed@example.com"):
                        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": old_fingerprint})
                        self.assertEqual(response.status_code, 302)
                        email.refresh_from_db()
                        self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)
                        continue

                response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": old_fingerprint})
                self.assertEqual(response.status_code, 302)
                email.refresh_from_db()
                self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)

    def test_unpublished_working_draft_changes_do_not_invalidate_preview(self):
        self.client.login(username="inna", password="password")
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = self.make_draft(batch=batch)
        self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        email.refresh_from_db()
        from updates.email_preparation import preview_fingerprint

        old_fingerprint = preview_fingerprint(email)
        self.template.subject = "Working draft {{ client_name }}"
        self.template.html_body = "<p>Working draft</p>"
        self.template.text_body = "Working draft"
        self.template.save()
        self.digest.html_body = "<p>Working draft digest</p>"
        self.digest.text_body = "Working draft digest"
        self.digest.save()

        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": old_fingerprint})

        self.assertEqual(response.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)

    @override_settings(EMAIL_FROM_NAME="Baltikons", EMAIL_FROM_ADDRESS="baltikon@baltikon.lv", EMAIL_REPLY_TO="baltikon@baltikon.lv")
    def test_confirmed_snapshots_are_immutable_and_per_recipient(self):
        manual_template = EmailTemplate.objects.create(
            name="Manual immutable",
            kind=EmailTemplate.TemplateKind.MANUAL_UPDATE,
            subject="Files for {{ client_name }}",
            html_body="<p>Files</p>",
            text_body="Files",
        )
        manual_version = manual_template.create_version(created_by=self.admin_user)
        package, zip_path = self.make_synthetic_package()
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        first = create_email_draft(
            distribution=self.own,
            recipient_email="client@example.com",
            template_version=manual_version,
            digest_version=self.digest_version,
            channel=self.channel,
            package=package,
            created_by=self.curator_user,
            preparation_batch=batch,
        )
        second = create_email_draft(
            distribution=self.own,
            recipient_email="second@example.com",
            template_version=manual_version,
            digest_version=self.digest_version,
            channel=self.channel,
            package=package,
            created_by=self.curator_user,
            preparation_batch=batch,
        )
        self.client.login(username="inna", password="password")
        self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        first.refresh_from_db()
        second.refresh_from_db()
        self.client.post(
            reverse("communication_edit_email", args=[second.pk]),
            {
                "subject_snapshot": "Individual subject",
                "html_body_snapshot": "<p>Individual body</p>",
                "text_body_snapshot": "Individual body",
            },
        )
        self.client.get(reverse("communication_preview_batch", args=[batch.pk]))
        first.refresh_from_db()
        second.refresh_from_db()
        from updates.email_preparation import preview_fingerprint

        response = self.client.post(
            reverse("communication_confirm_batch", args=[batch.pk]),
            {
                f"fingerprint_{first.pk}": preview_fingerprint(first),
                f"fingerprint_{second.pk}": preview_fingerprint(second),
            },
        )
        self.assertEqual(response.status_code, 302)
        first.refresh_from_db()
        second.refresh_from_db()
        original_first = {
            "subject": first.subject_snapshot,
            "html": first.html_body_snapshot,
            "text": first.text_body_snapshot,
            "recipient": first.recipient_email,
            "from": first.from_email_snapshot,
            "reply_to": first.reply_to_email_snapshot,
            "template_version": first.template_version_id,
            "digest_version": first.digest_version_id,
        }
        original_second_subject = second.subject_snapshot

        self.template.subject = "Changed later {{ client_name }}"
        self.template.save()
        self.digest.html_body = "<p>Changed later</p>"
        self.digest.save()
        package.zip_sha256 = hashlib.sha256(b"later").hexdigest()
        package.zip_size += 1
        package.save(update_fields=["zip_sha256", "zip_size"])
        first.refresh_from_db()
        second.refresh_from_db()

        self.assertEqual(first.subject_snapshot, original_first["subject"])
        self.assertEqual(first.html_body_snapshot, original_first["html"])
        self.assertEqual(first.text_body_snapshot, original_first["text"])
        self.assertEqual(first.recipient_email, original_first["recipient"])
        self.assertEqual(first.from_email_snapshot, original_first["from"])
        self.assertEqual(first.reply_to_email_snapshot, original_first["reply_to"])
        self.assertEqual(first.template_version_id, original_first["template_version"])
        self.assertEqual(first.digest_version_id, original_first["digest_version"])
        self.assertEqual(second.subject_snapshot, original_second_subject)
        self.assertEqual(OutgoingEmailAttachment.objects.count(), 2)
        self.assertEqual(first.attachment_snapshot.sha256, sha256_file(zip_path))
        self.assertEqual(first.attachment_snapshot.size, zip_path.stat().st_size)
        self.assertEqual(second.attachment_snapshot.sha256, first.attachment_snapshot.sha256)

        repeat = self.client.post(
            reverse("communication_confirm_batch", args=[batch.pk]),
            {
                f"fingerprint_{first.pk}": preview_fingerprint(first),
                f"fingerprint_{second.pk}": preview_fingerprint(second),
            },
        )
        self.assertEqual(repeat.status_code, 302)
        self.assertEqual(OutgoingEmailAttachment.objects.count(), 2)

    def test_repeated_prepare_post_with_same_token_reuses_existing_batch(self):
        self.client.login(username="inna", password="password")
        page = self.client.get(reverse("communication_prepare"), {"distribution": self.own.pk})
        token = page.context["form"].initial["prepare_token"]
        payload = {
            "prepare_action": "create",
            "prepare_token": token,
            "distributions": str(self.own.pk),
            "selected_emails": [f"{self.own.pk}:client@example.com"],
            "template": self.template.pk,
            "channel": self.channel.pk,
            "digest": self.digest.pk,
        }

        first = self.client.post(reverse("communication_prepare"), payload)
        second = self.client.post(reverse("communication_prepare"), payload)

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(EmailPreparationBatch.objects.count(), 1)
        self.assertEqual(OutgoingEmail.objects.count(), 1)

    def make_synthetic_package(self):
        zip_path = Path(tempfile.gettempdir()) / f"updmon-e4c-{uuid4().hex}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("CONS#DD0706#0000.ANS", "one")
            archive.writestr("RLAW398#DD0706#0000.ANS", "two")
            archive.writestr("RLAW398#DD0706#0001.ANS", "three")
            archive.writestr("RLAW398#DD0706#0002.ANS", "four")
        zip_sha = sha256_file(zip_path)
        self.addCleanup(lambda: zip_path.exists() and zip_path.unlink())
        package = UpdatePackage.objects.create(
            title="Synthetic E4C package",
            version_number=1,
            valid_from=timezone.localdate(),
            status=UpdatePackage.PackageStatus.ACTIVE,
            validation_status=UpdatePackage.ValidationStatus.VALID,
            created_by=self.admin_user,
            activated_by=self.admin_user,
            activated_at=timezone.now(),
            date_token="0706",
            package_fingerprint=hashlib.sha256(f"e4c-{zip_sha}".encode()).hexdigest(),
            source_total_size=14,
            zip_filename=zip_path.name,
            zip_storage_path=str(zip_path),
            zip_size=zip_path.stat().st_size,
            zip_sha256=zip_sha,
            zip_created_at=timezone.now(),
            email_usable=True,
        )
        for index, name in enumerate(["CONS#DD0706#0000.ANS", "RLAW398#DD0706#0000.ANS", "RLAW398#DD0706#0001.ANS", "RLAW398#DD0706#0002.ANS"], start=1):
            UpdatePackageFile.objects.create(
                package=package,
                file_index=index,
                canonical_filename=name,
                original_filename=name,
                storage_path=f"synthetic/{name}",
                size=index,
                sha256=hashlib.sha256(name.encode()).hexdigest(),
                mime_type="application/octet-stream",
            )
        return package, zip_path

    def make_draft(self, *, batch, recipient_email="client@example.com"):
        from updates.email_preparation import create_email_draft

        return create_email_draft(
            distribution=self.own,
            recipient_email=recipient_email,
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.curator_user,
            preparation_batch=batch,
        )


class EmailTemplateManagementUITests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(username="manager", password="password")
        self.manager.user_permissions.add(Permission.objects.get(codename="manage_email_templates"))
        self.curator = User.objects.create_user(username="curator", password="password")
        self.curator.user_permissions.add(Permission.objects.get(codename="prepare_email"))
        self.template = EmailTemplate.objects.create(
            name="Reminder",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Hello {{ client_name }}",
            html_body="<p>Hello {{ client_name }}</p>",
            text_body="Hello {{ client_name }}",
            created_by=self.manager,
        )

    def test_curator_without_permission_cannot_access_template_editor(self):
        self.client.login(username="curator", password="password")

        response = self.client.get(reverse("email_template_list"))

        self.assertEqual(response.status_code, 403)

    def test_manager_can_see_template_list_and_communications_navigation(self):
        self.client.login(username="manager", password="password")

        response = self.client.get(reverse("email_template_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Шаблоны писем")
        self.assertContains(response, "Коммуникации")

    def test_save_draft_sanitizes_html_and_generates_text(self):
        self.client.login(username="manager", password="password")

        response = self.client.post(
            reverse("email_template_create"),
            {
                "name": "Unsafe paste",
                "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                "subject": "Subject {{ client_name }}",
                "html_body": '<p class="MsoNormal" onclick="bad()">Text</p><script>bad()</script><iframe src="bad"></iframe><img src="https://track.example/pixel"><a href="javascript:bad()">bad</a><a href="https://safe.example">safe</a>',
                "text_body": "",
                "auto_text": "on",
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        template = EmailTemplate.objects.get(name="Unsafe paste")
        self.assertNotIn("script", template.html_body)
        self.assertNotIn("iframe", template.html_body)
        self.assertNotIn("<form", template.html_body)
        self.assertNotIn("MsoNormal", template.html_body)
        self.assertNotIn("style=", template.html_body)
        self.assertNotIn("data-", template.html_body)
        self.assertNotIn("onclick", template.html_body)
        self.assertNotIn("javascript", template.html_body)
        self.assertNotIn("<img", template.html_body)
        self.assertIn('href="https://safe.example"', template.html_body)
        self.assertIn("Text", template.text_body)

    def test_save_draft_preserves_plain_text_line_breaks_as_html(self):
        self.client.login(username="manager", password="password")

        response = self.client.post(
            reverse("email_template_create"),
            {
                "name": "Signature line breaks",
                "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                "subject": "Subject",
                "html_body": "С уважением,\n{{ curator_name }}\n{{ curator_position }}\nТел.: {{ curator_phone }}\n{{ curator_signature }}",
                "text_body": "",
                "auto_text": "on",
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        template = EmailTemplate.objects.get(name="Signature line breaks")
        self.assertIn("<p>С уважением,<br>{{ curator_name }}<br>{{ curator_position }}<br>Тел.: {{ curator_phone }}<br>{{ curator_signature }}</p>", template.html_body)
        self.assertIn("С уважением,\n{{ curator_name }}\n{{ curator_position }}\nТел.: {{ curator_phone }}", template.text_body)

    def test_save_draft_converts_editor_div_lines_to_safe_paragraphs(self):
        self.client.login(username="manager", password="password")

        response = self.client.post(
            reverse("email_template_create"),
            {
                "name": "Editor div lines",
                "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                "subject": "Subject",
                "html_body": "<div>С уважением,</div><div>{{ curator_name }}</div><div>{{ curator_phone }}</div><div>{{ curator_position }}</div><div>{{ curator_signature }}</div>",
                "text_body": "",
                "auto_text": "on",
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        template = EmailTemplate.objects.get(name="Editor div lines")
        self.assertIn("<p>{{ curator_name }}</p><p>{{ curator_phone }}</p>", template.html_body)
        self.assertIn("{{ curator_name }}\n{{ curator_phone }}\n{{ curator_position }}", template.text_body)

    def test_sanitizer_preserves_allowed_formatting_links_and_lists(self):
        self.client.login(username="manager", password="password")

        response = self.client.post(
            reverse("email_template_create"),
            {
                "name": "Allowed formatting",
                "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                "subject": "Subject",
                "html_body": '<h2>Heading</h2><p><strong>Bold</strong> <em>Italic</em></p><ul><li>One</li></ul><ol><li>Two</li></ol><a href="mailto:test@example.com">Mail</a>',
                "text_body": "Manual plain",
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        template = EmailTemplate.objects.get(name="Allowed formatting")
        self.assertIn("<h2>Heading</h2>", template.html_body)
        self.assertIn("<strong>Bold</strong>", template.html_body)
        self.assertIn("<em>Italic</em>", template.html_body)
        self.assertIn("<ul><li>One</li></ul>", template.html_body)
        self.assertIn("<ol><li>Two</li></ol>", template.html_body)
        self.assertIn('href="mailto:test@example.com"', template.html_body)
        self.assertEqual(template.text_body, "Manual plain")

    def test_variables_are_validated_in_subject_html_and_plain_text(self):
        self.client.login(username="manager", password="password")
        cases = [
            {"subject": "{{ bad_subject }}", "html_body": "<p>Hello</p>", "text_body": "Hello"},
            {"subject": "Hello", "html_body": "<p>{{ bad_html }}</p>", "text_body": "Hello"},
            {"subject": "Hello", "html_body": "<p>Hello</p>", "text_body": "{{ bad_text }}"},
        ]
        for index, payload in enumerate(cases):
            response = self.client.post(
                reverse("email_template_create"),
                {
                    "name": f"Unknown variable {index}",
                    "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                    "is_active": "on",
                    **payload,
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertFalse(EmailTemplate.objects.filter(name=f"Unknown variable {index}").exists())

    def test_variable_values_are_escaped_when_rendered(self):
        rendered = render_template_text("Hello {{ client_name }}", {"client_name": '<img src=x onerror="bad()">'}, html=True)

        self.assertIn(escape('<img src=x onerror="bad()">'), rendered)
        self.assertNotIn("<img", rendered)

    def test_installation_and_receive_path_variables_are_rendered_safely(self):
        distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            curator_code="10",
            installation_path=r"C:/Baltikon/",
            installation_path_confirmed=True,
        )
        CuratorAccount.objects.update_or_create(code="10", defaults={"display_name": "Manager", "user": self.manager})
        template = EmailTemplate.objects.create(
            name="Path variables",
            kind=EmailTemplate.TemplateKind.MANUAL_UPDATE,
            subject="Path {{ receive_path }}",
            html_body="<p>{{ installation_path }}</p><p>{{ receive_path }}</p>",
            text_body="{{ installation_path }}\n{{ receive_path }}",
            created_by=self.manager,
        )
        version = template.create_version(created_by=self.manager)

        email = create_email_draft(
            distribution=distribution,
            recipient_email="client@example.com",
            template_version=version,
            channel=EmailChannel.objects.create(name="file", env_prefix="PATH_TEST", is_active=True),
            created_by=self.manager,
            preparation_batch=EmailPreparationBatch.objects.create(created_by=self.manager),
        )

        self.assertIn(r"C:\Baltikon", email.html_body_snapshot)
        self.assertIn(r"C:\Baltikon\RECEIVE", email.html_body_snapshot)
        self.assertNotIn(r"RECEIVE\RECEIVE", email.html_body_snapshot)
        self.assertNotIn("в папку папку", email.html_body_snapshot)

    def test_manual_update_file_instruction_preview_uses_clean_receive_path(self):
        CuratorAccount.objects.update_or_create(code="10", defaults={"display_name": "Manager", "user": self.manager})
        digest = UpdateDigest.objects.create(
            title="Synthetic digest",
            update_period="synthetic",
            html_body="<h2>Что нового в последнем обновлении</h2><ol><li>Тестовый обзор.</li></ol>",
            text_body="Что нового в последнем обновлении\n\n1. Тестовый обзор.",
            status=UpdateDigest.DigestStatus.ACTIVE,
            created_by=self.manager,
        )
        digest_version = digest.create_version(created_by=self.manager)
        template = EmailTemplate.objects.create(
            name="Manual ZIP instruction",
            kind=EmailTemplate.TemplateKind.MANUAL_UPDATE,
            subject="Файлы и инструкция для восстановления обновлений",
            html_body="<p>Скопируйте эти четыре файла в папку <strong>{{ receive_path }}</strong>.</p>{{ latest_update_digest }}",
            text_body="Скопируйте эти четыре файла в папку {{ receive_path }}.\n\n{{ latest_update_digest }}",
            created_by=self.manager,
        )
        version = template.create_version(created_by=self.manager)
        channel = EmailChannel.objects.create(name="file", env_prefix="PATH_PREVIEW", is_active=True)
        batch = EmailPreparationBatch.objects.create(created_by=self.manager)
        confirmed = ClientDistribution.objects.create(
            distr_no="2450",
            client_title="Confirmed Path",
            curator_code="10",
            installation_path=r"C:\Baltikon",
            installation_path_confirmed=True,
        )
        fallback = ClientDistribution.objects.create(distr_no="2451", client_title="Fallback Path", curator_code="10")

        confirmed_email = create_email_draft(
            distribution=confirmed,
            recipient_email="confirmed@example.com",
            template_version=version,
            digest_version=digest_version,
            channel=channel,
            created_by=self.manager,
            preparation_batch=batch,
        )
        fallback_email = create_email_draft(
            distribution=fallback,
            recipient_email="fallback@example.com",
            template_version=version,
            digest_version=digest_version,
            channel=channel,
            created_by=self.manager,
            preparation_batch=batch,
        )

        self.assertIn(r"C:\Baltikon\RECEIVE", confirmed_email.html_body_snapshot)
        self.assertIn(r"C:\Baltikon\RECEIVE", confirmed_email.text_body_snapshot)
        self.assertIn("RECEIVE внутри папки установленной системы", fallback_email.html_body_snapshot)
        self.assertIn("RECEIVE внутри папки установленной системы", fallback_email.text_body_snapshot)
        for email in (confirmed_email, fallback_email):
            self.assertEqual(email.subject_snapshot, "Файлы и инструкция для восстановления обновлений")
            self.assertIn("Что нового в последнем обновлении", email.html_body_snapshot)
            self.assertIn("Что нового в последнем обновлении", email.text_body_snapshot)
            self.assertNotIn("в папку папку", email.html_body_snapshot)
            self.assertNotIn("в папку папку", email.text_body_snapshot)
            self.assertNotIn("{{", email.html_body_snapshot)
            self.assertNotIn("{{", email.text_body_snapshot)
            self.assertNotIn("<img", email.html_body_snapshot)
            self.assertNotIn("tracking", email.html_body_snapshot.lower())

    def test_receive_path_uses_confirmed_installation_path_and_fallback(self):
        confirmed_c = ClientDistribution.objects.create(
            distr_no="2444",
            client_title="Confirmed C",
            installation_path=r"C:\Baltikon",
            installation_path_confirmed=True,
        )
        confirmed_f = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Confirmed F",
            installation_path=r"F:\Baltikon\\",
            installation_path_confirmed=True,
        )
        program_files = ClientDistribution.objects.create(
            distr_no="2446",
            client_title="Program Files",
            installation_path=r"C:\Program Files\Baltikon",
            installation_path_confirmed=True,
        )
        already_receive = ClientDistribution.objects.create(
            distr_no="2447",
            client_title="Already Receive",
            installation_path=r"C:\Baltikon\RECEIVE\\",
            installation_path_confirmed=True,
        )
        unconfirmed = ClientDistribution.objects.create(
            distr_no="2448",
            client_title="Unconfirmed",
            installation_path=r"D:\Baltikon",
            installation_path_confirmed=False,
        )
        empty = ClientDistribution.objects.create(distr_no="2449", client_title="Empty")

        fallback = "RECEIVE внутри папки установленной системы «Консультант-Бухгалтер»"
        self.assertEqual(receive_path_for_distribution(confirmed_c), r"C:\Baltikon\RECEIVE")
        self.assertEqual(receive_path_for_distribution(confirmed_f), r"F:\Baltikon\RECEIVE")
        self.assertEqual(receive_path_for_distribution(program_files), r"C:\Program Files\Baltikon\RECEIVE")
        self.assertEqual(receive_path_for_distribution(already_receive), r"C:\Baltikon\RECEIVE")
        self.assertEqual(receive_path_for_distribution(unconfirmed), fallback)
        self.assertEqual(receive_path_for_distribution(empty), fallback)
        self.assertNotIn("папку", receive_path_for_distribution(empty))

    def test_manual_plain_text_is_not_overwritten_when_auto_text_disabled(self):
        self.client.login(username="manager", password="password")

        response = self.client.post(
            reverse("email_template_create"),
            {
                "name": "Manual plain",
                "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                "subject": "Subject",
                "html_body": "<p>HTML text</p>",
                "text_body": "Curator adjusted plain text",
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(EmailTemplate.objects.get(name="Manual plain").text_body, "Curator adjusted plain text")

    def test_empty_html_and_plain_text_show_validation_errors(self):
        self.client.login(username="manager", password="password")

        response = self.client.post(
            reverse("email_template_create"),
            {
                "name": "Empty content",
                "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                "subject": "Subject",
                "html_body": "",
                "text_body": "",
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(EmailTemplate.objects.filter(name="Empty content").exists())

    def test_unknown_variable_blocks_draft_save(self):
        self.client.login(username="manager", password="password")

        response = self.client.post(
            reverse("email_template_create"),
            {
                "name": "Unknown variable",
                "kind": EmailTemplate.TemplateKind.SOFT_REMINDER,
                "subject": "{{ secret_value }}",
                "html_body": "<p>Hello</p>",
                "text_body": "Hello",
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(EmailTemplate.objects.filter(name="Unknown variable").exists())

    def test_publish_creates_immutable_version_and_blocks_duplicate_publish(self):
        self.client.login(username="manager", password="password")

        first = self.client.post(reverse("email_template_detail", args=[self.template.pk]), {"template_action": "publish"})
        second = self.client.post(reverse("email_template_detail", args=[self.template.pk]), {"template_action": "publish"})

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(self.template.versions.count(), 1)
        version = self.template.versions.get()
        self.template.subject = "Draft changed {{ client_name }}"
        self.template.save()
        version.refresh_from_db()
        self.assertEqual(version.subject, "Hello {{ client_name }}")

    def test_version_can_be_used_as_new_draft_without_creating_outgoing_email(self):
        version = self.template.create_version(created_by=self.manager)
        self.template.subject = "Other draft {{ client_name }}"
        self.template.save()
        self.client.login(username="manager", password="password")

        response = self.client.post(reverse("email_template_use_version_as_draft", args=[self.template.pk, version.version_number]))

        self.assertEqual(response.status_code, 302)
        self.template.refresh_from_db()
        self.assertEqual(self.template.subject, version.subject)
        self.assertEqual(OutgoingEmail.objects.count(), 0)

    def test_preview_page_does_not_create_email_or_action_with_content(self):
        self.template.create_version(created_by=self.manager)
        self.client.login(username="manager", password="password")

        response = self.client.get(reverse("email_template_detail", args=[self.template.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Тестовый клиент")
        self.assertEqual(OutgoingEmail.objects.count(), 0)
        self.assertFalse(UserActionLog.objects.filter(description__contains="Тестовый клиент").exists())

    def test_template_editor_buttons_have_accessible_labels(self):
        self.client.login(username="manager", password="password")

        response = self.client.get(reverse("email_template_detail", args=[self.template.pk]))

        self.assertContains(response, 'aria-label="Жирный"')
        self.assertContains(response, 'title="Вставить ссылку"')
        self.assertContains(response, 'aria-pressed="false"')

    def test_template_editor_uses_compact_two_column_live_preview_layout(self):
        self.client.login(username="manager", password="password")

        response = self.client.get(reverse("email_template_detail", args=[self.template.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="template-editor-bar"')
        self.assertContains(response, 'class="template-settings-grid"')
        self.assertContains(response, 'class="variable-chip-list"')
        self.assertContains(response, "{{ receive_path }}")
        self.assertContains(response, "{{ installation_path }}")
        self.assertContains(response, 'data-template-tab="html"')
        self.assertContains(response, 'data-template-tab="text"')
        self.assertContains(response, 'data-template-preview-frame')
        self.assertContains(response, 'data-preview-mode="desktop"')
        self.assertContains(response, 'data-preview-mode="mobile"')
        self.assertContains(response, 'form="template-draft-form"')
        self.assertContains(response, 'form="template-publish-form"')

    def test_changing_draft_does_not_change_existing_outgoing_email(self):
        version = self.template.create_version(created_by=self.manager)
        distribution = ClientDistribution.objects.create(distr_no="1445", client_title="Client", curator_code="10", email="client@example.com")
        CuratorAccount.objects.update_or_create(code="10", defaults={"display_name": "Curator", "user": self.curator})
        channel = EmailChannel.objects.create(
            name="Channel",
            env_prefix="TEST",
            is_active=True,
            from_name="Baltikons",
            from_email="baltikon@example.com",
            reply_to_email="reply@example.com",
        )
        batch = EmailPreparationBatch.objects.create(created_by=self.curator)
        from updates.email_preparation import create_email_draft

        email = create_email_draft(
            distribution=distribution,
            recipient_email="client@example.com",
            template_version=version,
            channel=channel,
            preparation_batch=batch,
            created_by=self.curator,
        )
        original_snapshot = email.subject_snapshot

        self.template.subject = "Changed draft {{ client_name }}"
        self.template.save()

        email.refresh_from_db()
        version.refresh_from_db()
        self.assertEqual(email.subject_snapshot, original_snapshot)
        self.assertEqual(version.subject, "Hello {{ client_name }}")

    def test_template_change_views_require_csrf_and_post_for_mutations(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.login(username="manager", password="password")

        publish_get = csrf_client.get(reverse("email_template_detail", args=[self.template.pk]), {"template_action": "publish"})
        publish_post = csrf_client.post(reverse("email_template_detail", args=[self.template.pk]), {"template_action": "publish"})
        use_version_get = csrf_client.get(reverse("email_template_use_version_as_draft", args=[self.template.pk, 1]))

        self.assertEqual(publish_get.status_code, 200)
        self.assertEqual(publish_post.status_code, 403)
        self.assertEqual(use_version_get.status_code, 405)
        self.assertEqual(EmailTemplateVersion.objects.filter(template=self.template).count(), 0)

    def test_curator_direct_urls_are_forbidden_for_all_template_management_operations(self):
        version = self.template.create_version(created_by=self.manager)
        self.client.login(username="curator", password="password")
        urls = [
            reverse("email_template_list"),
            reverse("email_template_create"),
            reverse("email_template_detail", args=[self.template.pk]),
            reverse("email_template_version_detail", args=[self.template.pk, version.version_number]),
        ]
        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403)
        response = self.client.post(reverse("email_template_use_version_as_draft", args=[self.template.pk, version.version_number]))
        self.assertEqual(response.status_code, 403)

    def test_template_menu_hidden_without_permission_but_published_template_can_be_used(self):
        self.template.create_version(created_by=self.manager)
        distribution = ClientDistribution.objects.create(
            distr_no="1445",
            client_title="Own",
            curator_code="10",
            curator_name="Curator",
            email="client@example.com",
        )
        CuratorAccount.objects.update_or_create(code="10", defaults={"display_name": "Curator", "user": self.curator})
        channel = EmailChannel.objects.create(
            name="Channel",
            env_prefix="TEST",
            is_active=True,
            from_name="Baltikons",
            from_email="baltikon@example.com",
            reply_to_email="reply@example.com",
        )
        self.client.login(username="curator", password="password")

        page = self.client.get(reverse("communication_prepare"), {"distribution": distribution.pk})
        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(distribution.pk),
                "selected_emails": [f"{distribution.pk}:client@example.com"],
                "template": self.template.pk,
                "channel": channel.pk,
            },
        )

        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Шаблоны писем", status_code=200)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(OutgoingEmail.objects.count(), 1)


class UpdateDigestManagementUITests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(username="digest-manager", password="password")
        self.manager.user_permissions.add(Permission.objects.get(codename="manage_update_digests"))
        self.curator = User.objects.create_user(username="digest-curator", password="password")
        self.curator.user_permissions.add(Permission.objects.get(codename="prepare_email"))
        self.digest = UpdateDigest.objects.create(
            title="July overview",
            update_period="Июль 2026",
            html_body="<p>Вводный абзац.</p><h2>Практика</h2><ul><li>Пункт</li></ul><p>Заключение.</p>",
            text_body="Вводный абзац.\nПрактика\nПункт\nЗаключение.",
            status=UpdateDigest.DigestStatus.ACTIVE,
            created_by=self.manager,
        )
        self.template = EmailTemplate.objects.create(
            name="Reminder",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Hello {{ client_name }}",
            html_body="<p>{{ latest_update_digest }}</p>",
            text_body="{{ latest_update_digest }}",
        )
        self.template_version = self.template.create_version(created_by=self.manager)
        self.channel = EmailChannel.objects.create(
            name="Channel",
            env_prefix="TEST",
            is_active=True,
            from_name="Baltikons",
            from_email="baltikon@example.com",
            reply_to_email="reply@example.com",
        )
        self.distribution = ClientDistribution.objects.create(
            distr_no="1445",
            client_title="Client",
            curator_code="10",
            curator_name="Curator",
            email="client@example.com",
        )
        CuratorAccount.objects.update_or_create(code="10", defaults={"display_name": "Curator", "user": self.curator})

    def test_manager_can_list_search_filter_and_navigation_contains_digest_link(self):
        self.digest.create_version(created_by=self.manager)
        self.client.login(username="digest-manager", password="password")

        response = self.client.get(reverse("update_digest_list"), {"q": "Практика", "status": UpdateDigest.DigestStatus.ACTIVE})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Обзоры обновлений")
        self.assertContains(response, "July overview")
        self.assertContains(response, "Коммуникации")
        self.assertContains(response, "Готов к использованию")
        self.assertNotIn(">Активен<", response.content.decode("utf-8"))

    def test_curator_without_permission_cannot_access_digest_management_urls(self):
        version = self.digest.create_version(created_by=self.manager)
        self.client.login(username="digest-curator", password="password")
        urls = [
            reverse("update_digest_list"),
            reverse("update_digest_create"),
            reverse("update_digest_detail", args=[self.digest.pk]),
            reverse("update_digest_version_detail", args=[self.digest.pk, version.version_number]),
        ]

        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403)
        response = self.client.post(reverse("update_digest_use_version_as_draft", args=[self.digest.pk, version.version_number]))
        self.assertEqual(response.status_code, 403)

    def test_save_draft_sanitizes_html_and_generates_plain_text(self):
        self.client.login(username="digest-manager", password="password")

        response = self.client.post(
            reverse("update_digest_create"),
            {
                "title": "Unsafe digest",
                "update_period": "Август 2026",
                "html_body": '<p class="MsoNormal" style="color:red" data-x="1" onclick="bad()">Text</p><script>bad()</script><iframe src="bad"></iframe><form><input></form><img src="https://track.example/pixel"><a href="javascript:bad()">bad</a><a href="https://safe.example">safe</a><h2>Раздел</h2><ol><li>Шаг</li></ol>',
                "text_body": "",
                "auto_text": "on",
                "status": UpdateDigest.DigestStatus.DRAFT,
            },
        )

        self.assertEqual(response.status_code, 302)
        digest = UpdateDigest.objects.get(title="Unsafe digest")
        self.assertNotIn("script", digest.html_body)
        self.assertNotIn("iframe", digest.html_body)
        self.assertNotIn("<form", digest.html_body)
        self.assertNotIn("<img", digest.html_body)
        self.assertNotIn("onclick", digest.html_body)
        self.assertNotIn("style=", digest.html_body)
        self.assertNotIn("data-", digest.html_body)
        self.assertNotIn("javascript", digest.html_body)
        self.assertIn("<h2>Раздел</h2>", digest.html_body)
        self.assertIn("<ol><li>Шаг</li></ol>", digest.html_body)
        self.assertIn('href="https://safe.example"', digest.html_body)
        self.assertIn("Text", digest.text_body)

    def test_manual_plain_text_is_not_overwritten_when_auto_text_disabled(self):
        self.client.login(username="digest-manager", password="password")

        response = self.client.post(
            reverse("update_digest_create"),
            {
                "title": "Manual digest",
                "update_period": "Август 2026",
                "html_body": "<p>HTML digest</p>",
                "text_body": "Manual plain digest",
                "status": UpdateDigest.DigestStatus.DRAFT,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(UpdateDigest.objects.get(title="Manual digest").text_body, "Manual plain digest")

    def test_empty_digest_content_has_validation_errors(self):
        self.client.login(username="digest-manager", password="password")

        response = self.client.post(
            reverse("update_digest_create"),
            {
                "title": "Empty digest",
                "update_period": "Август 2026",
                "html_body": "",
                "text_body": "",
                "status": UpdateDigest.DigestStatus.DRAFT,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(UpdateDigest.objects.filter(title="Empty digest").exists())

    def test_publish_creates_one_immutable_version_and_blocks_duplicate(self):
        self.client.login(username="digest-manager", password="password")

        first = self.client.post(reverse("update_digest_detail", args=[self.digest.pk]), {"digest_action": "publish"})
        second = self.client.post(reverse("update_digest_detail", args=[self.digest.pk]), {"digest_action": "publish"})

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(self.digest.versions.count(), 1)
        version = self.digest.versions.get()
        self.digest.html_body = "<p>Changed draft</p>"
        self.digest.save()
        version.refresh_from_db()
        self.assertIn("Вводный", version.html_body)

    def test_digest_draft_change_does_not_change_existing_email_or_version(self):
        digest_version = self.digest.create_version(created_by=self.manager)
        batch = EmailPreparationBatch.objects.create(created_by=self.curator)
        email = create_email_draft(
            distribution=self.distribution,
            recipient_email="client@example.com",
            template_version=self.template_version,
            digest_version=digest_version,
            channel=self.channel,
            created_by=self.curator,
            preparation_batch=batch,
        )
        original_html = email.html_body_snapshot
        self.digest.html_body = "<p>Changed draft digest</p>"
        self.digest.save()

        digest_version.refresh_from_db()
        email.refresh_from_db()
        self.assertIn("Вводный", digest_version.html_body)
        self.assertEqual(email.html_body_snapshot, original_html)

    def test_preparation_uses_only_active_published_digests_and_shows_version(self):
        active_version = self.digest.create_version(created_by=self.manager)
        draft_digest = UpdateDigest.objects.create(title="Draft digest", html_body="<p>Draft</p>", text_body="Draft", status=UpdateDigest.DigestStatus.DRAFT)
        draft_digest.create_version(created_by=self.manager)
        unpublished = UpdateDigest.objects.create(title="Unpublished active", html_body="<p>No version</p>", text_body="No version", status=UpdateDigest.DigestStatus.ACTIVE)
        archived = UpdateDigest.objects.create(title="Archived digest", html_body="<p>Archived</p>", text_body="Archived", status=UpdateDigest.DigestStatus.ARCHIVED)
        archived.create_version(created_by=self.manager)
        self.client.login(username="digest-curator", password="password")

        page = self.client.get(reverse("communication_prepare"), {"distribution": self.distribution.pk})
        response = self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.distribution.pk),
                "selected_emails": [f"{self.distribution.pk}:client@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
            },
        )

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "July overview")
        self.assertContains(page, "Июль 2026")
        self.assertContains(page, f"v{active_version.version_number}")
        self.assertContains(page, "Готов к использованию")
        self.assertNotContains(page, "Draft digest")
        self.assertNotContains(page, "Unpublished active")
        self.assertNotContains(page, "Archived digest")
        self.assertEqual(response.status_code, 302)
        email = OutgoingEmail.objects.get()
        self.assertEqual(email.digest_version_id, active_version.pk)
        self.assertIn("Вводный абзац", email.html_body_snapshot)
        self.assertIn("Практика", email.html_body_snapshot)
        self.assertIn("Вводный абзац", email.text_body_snapshot)
        self.assertIn("Практика", email.text_body_snapshot)

        preview = self.client.get(reverse("communication_preview_batch", args=[email.preparation_batch_id]))
        self.assertContains(preview, "July overview")
        self.assertContains(preview, "Июль 2026")
        self.assertContains(preview, f"v{active_version.version_number}")
        self.assertContains(preview, "Постановка на отправку не равна доставке")

    def test_new_digest_version_does_not_replace_already_prepared_email(self):
        old_version = self.digest.create_version(created_by=self.manager)
        self.client.login(username="digest-curator", password="password")
        self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.distribution.pk),
                "selected_emails": [f"{self.distribution.pk}:client@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
            },
        )
        old_email = OutgoingEmail.objects.get()
        self.digest.html_body = "<p>New digest version</p>"
        self.digest.text_body = "New digest version"
        self.digest.save()
        new_version = self.digest.create_version(created_by=self.manager)
        self.client.post(
            reverse("communication_prepare"),
            {
                "prepare_action": "create",
                "distributions": str(self.distribution.pk),
                "selected_emails": [f"{self.distribution.pk}:client@example.com"],
                "template": self.template.pk,
                "channel": self.channel.pk,
                "digest": self.digest.pk,
            },
        )

        old_email.refresh_from_db()
        new_email = OutgoingEmail.objects.exclude(pk=old_email.pk).get()
        self.assertEqual(old_email.digest_version_id, old_version.pk)
        self.assertEqual(new_email.digest_version_id, new_version.pk)
        self.assertIn("Вводный абзац", old_email.html_body_snapshot)
        self.assertIn("Вводный абзац", old_email.text_body_snapshot)
        self.assertNotIn("New digest version", old_email.html_body_snapshot)
        self.assertNotIn("New digest version", old_email.text_body_snapshot)
        self.assertIn("New digest version", new_email.html_body_snapshot)
        self.assertIn("New digest version", new_email.text_body_snapshot)

    def test_preview_and_version_history_do_not_create_email_or_log_content(self):
        version = self.digest.create_version(created_by=self.manager)
        self.client.login(username="digest-manager", password="password")

        detail = self.client.get(reverse("update_digest_detail", args=[self.digest.pk]))
        version_page = self.client.get(reverse("update_digest_version_detail", args=[self.digest.pk, version.version_number]))

        self.assertEqual(detail.status_code, 200)
        self.assertEqual(version_page.status_code, 200)
        self.assertContains(detail, "sandbox")
        self.assertEqual(OutgoingEmail.objects.count(), 0)
        self.assertFalse(UserActionLog.objects.filter(description__contains="Вводный абзац").exists())
        log_payload = "\n".join(
            f"{log.title}\n{log.description}\n{log.metadata}"
            for log in UserActionLog.objects.all()
        )
        self.assertNotIn("Вводный абзац", log_payload)
        self.assertNotIn("Практика", log_payload)

    def test_use_version_as_draft_and_csrf_post_requirements(self):
        version = self.digest.create_version(created_by=self.manager)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.login(username="digest-manager", password="password")

        publish_get = csrf_client.get(reverse("update_digest_detail", args=[self.digest.pk]), {"digest_action": "publish"})
        publish_post = csrf_client.post(reverse("update_digest_detail", args=[self.digest.pk]), {"digest_action": "publish"})
        use_get = csrf_client.get(reverse("update_digest_use_version_as_draft", args=[self.digest.pk, version.version_number]))

        self.assertEqual(publish_get.status_code, 200)
        self.assertEqual(publish_post.status_code, 403)
        self.assertEqual(use_get.status_code, 405)

        self.digest.html_body = "<p>Other draft</p>"
        self.digest.save()
        self.client.login(username="digest-manager", password="password")
        response = self.client.post(reverse("update_digest_use_version_as_draft", args=[self.digest.pk, version.version_number]))
        self.assertEqual(response.status_code, 302)
        self.digest.refresh_from_db()
        self.assertEqual(self.digest.html_body, version.html_body)


class CommunicationQueueTests(CommunicationPreparationTests):
    def setUp(self):
        super().setUp()
        LOCMEM_OUTBOX.clear()
        FakeSMTPClient.instances.clear()
        FakeSMTPClient.behavior = "success"
        email_queue.SMTP_CLIENT_FACTORY = None

    def tearDown(self):
        email_queue.SMTP_CLIENT_FACTORY = None
        super().tearDown()

    def make_confirmed(self, *, batch=None, distribution=None, recipient_email="client@example.com"):
        batch = batch or EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = create_email_draft(
            distribution=distribution or self.own,
            recipient_email=recipient_email,
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.curator_user,
            preparation_batch=batch,
        )
        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.curator_user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.curator_user)
        return email

    def test_preview_batch_shows_guided_workflow_for_prepared_email(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = self.make_draft(batch=batch)
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_preview_batch", args=[batch.pk]))

        self.assertEqual(response.status_code, 200)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.PREVIEWED)
        self.assertContains(response, "Подготовка писем #")
        self.assertContains(response, "Путь подготовки писем")
        self.assertContains(response, "Следующий шаг:")
        self.assertContains(response, "Подтвердить выбранные письма")
        self.assertContains(response, "Действие по текущей подготовке")
        self.assertContains(response, "Письма в подготовке")
        self.assertEqual(response.context["batch_summary"]["previewed_count"], 1)
        self.assertEqual(response.context["batch_summary"]["confirmable_count"], 1)

    def test_preview_batch_uses_single_sample_for_multiple_uniform_emails(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        first = self.make_draft(batch=batch)
        second = create_email_draft(
            distribution=self.own,
            recipient_email="second@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.curator_user,
            preparation_batch=batch,
        )
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_preview_batch", args=[batch.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Образец письма", count=1)
        self.assertContains(response, '<iframe class="email-preview-frame"', count=1)
        self.assertContains(response, f'name="fingerprint_{first.pk}"')
        self.assertContains(response, f'name="fingerprint_{second.pk}"')
        self.assertTrue(response.context["batch_summary"]["is_uniform"])

    def test_preview_batch_after_confirmation_shows_queue_selection_path(self):
        self.curator_user.user_permissions.add(Permission.objects.get(codename="queue_test_email"))
        email = self.make_confirmed()
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_preview_batch", args=[email.preparation_batch_id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Выбрать подтверждённые · 1")
        self.assertContains(response, "data-batch-email-checkbox")
        self.assertContains(response, "Нет писем в статусе предпросмотра")
        self.assertContains(response, "Поставить на отправку")
        self.assertContains(response, "последний интерфейсный шаг перед автоматической обработкой")
        self.assertEqual(response.context["batch_summary"]["confirmed_count"], 1)
        self.assertEqual(response.context["batch_summary"]["queueable_count"], 1)

    def test_preview_batch_links_to_filtered_email_log(self):
        email = self.make_confirmed()
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_preview_batch", args=[email.preparation_batch_id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'{reverse("communication_email_list")}?batch={email.preparation_batch_id}')
        self.assertContains(response, "Статус отправки")
        self.assertContains(response, reverse("communication_sending_dashboard"))
        self.assertContains(response, "Управление отправкой")

    def test_email_log_filters_by_batch_and_preserves_status_filter(self):
        first_batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        second_batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        first_email = self.make_confirmed(batch=first_batch, recipient_email="first@example.com")
        second_email = self.make_confirmed(batch=second_batch, recipient_email="second@example.com")
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_email_list"), {"batch": first_batch.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_batch"], first_batch)
        self.assertContains(response, f"Статус отправки подготовки #{first_batch.pk}")
        self.assertContains(response, "К подготовке #")
        self.assertContains(response, "Общий журнал событий")
        self.assertContains(response, "Управление отправкой")
        self.assertContains(response, first_email.masked_recipient_email)
        self.assertNotContains(response, second_email.masked_recipient_email)
        self.assertContains(response, f"?batch={first_batch.pk}&status=confirmed")

    def test_batch_email_status_page_shows_user_friendly_flow_summary(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        confirmed = self.make_confirmed(batch=batch, recipient_email="first@example.com")
        delivered = self.make_confirmed(batch=batch, recipient_email="second@example.com")
        delivered.transition_to(OutgoingEmail.Status.QUEUED, actor=self.curator_user)
        delivered.transition_to(OutgoingEmail.Status.SENDING)
        delivered.transition_to(OutgoingEmail.Status.SUBMITTED)
        delivered.delivery_status = OutgoingEmail.DeliveryStatus.DELIVERED
        delivered.save(update_fields=["delivery_status", "updated_at"])
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_email_list"), {"batch": batch.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Путь подготовки и отправки писем")
        self.assertContains(response, "Следующий шаг")
        self.assertContains(response, "Поставить подтверждённые письма на отправку")
        self.assertContains(response, "«Передано SMTP» означает, что сервис принял письмо")
        self.assertContains(response, "После доставки в карточке клиента фиксируется итоговый контакт")
        self.assertContains(response, "Доставлено")
        self.assertEqual(response.context["queue_summary"]["total_count"], 2)
        self.assertEqual(response.context["queue_summary"]["confirmed_count"], 1)
        self.assertEqual(response.context["queue_summary"]["submitted_count"], 1)
        self.assertEqual(response.context["queue_summary"]["delivered_count"], 1)
        self.assertContains(response, confirmed.masked_recipient_email)
        self.assertContains(response, delivered.masked_recipient_email)

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="smtp", MAIL_EMERGENCY_STOP=True)
    def test_sending_dashboard_shows_safe_operator_overview(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        confirmed = self.make_confirmed(batch=batch, recipient_email="first@example.com")
        queued = self.make_confirmed(batch=batch, recipient_email="second@example.com")
        queued.transition_to(OutgoingEmail.Status.QUEUED, actor=self.curator_user)
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_sending_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Управление отправкой")
        self.assertContains(response, "Текущее состояние")
        self.assertContains(response, "Отправка остановлена")
        self.assertContains(response, "Готово к постановке")
        self.assertContains(response, "Ожидает отправки")
        self.assertContains(response, "Последние подготовки")
        self.assertContains(response, "Что требует действия")
        self.assertContains(response, "В карточку клиента попадёт только итоговый доставленный контакт")
        self.assertContains(response, "Поставить на отправку")
        self.assertContains(response, f"#{batch.pk}")
        self.assertContains(response, f'batch={batch.pk}&amp;status=confirmed')
        self.assertContains(response, reverse("communication_email_list") + "?status=confirmed")
        self.assertNotContains(response, ">Worker<")
        self.assertEqual(response.context["queue_summary"]["confirmed_count"], 1)
        self.assertEqual(response.context["queue_summary"]["queued_count"], 1)
        self.assertEqual(len(response.context["actionable_batches"]), 1)
        self.assertContains(response, "Журнал событий писем")
        self.assertNotContains(response, confirmed.recipient_email)

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=True)
    def test_sending_mode_defaults_to_settings_until_admin_changes_runtime_state(self):
        state = get_mail_sending_state()

        self.assertEqual(state.source, "settings")
        self.assertFalse(state.sending_enabled)
        self.assertTrue(state.emergency_stop)

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=True)
    def test_staff_can_temporarily_enable_sending_without_env_change(self):
        self.client.login(username="admin", password="password")

        response = self.client.post(
            reverse("communication_sending_mode"),
            {"action": "enable", "minutes": "10", "reason": "Controlled acceptance"},
        )

        self.assertRedirects(response, reverse("communication_sending_dashboard"))
        state = get_mail_sending_state()
        self.assertEqual(state.source, "database")
        self.assertTrue(state.sending_enabled)
        self.assertFalse(state.emergency_stop)
        self.assertEqual(state.recipient_policy, MailSendingControl.RecipientPolicy.TEST_ONLY)
        self.assertIsNotNone(state.enabled_until)
        self.assertTrue(MailSendingControl.objects.filter(pk=1, reason="Controlled acceptance", updated_by=self.admin_user).exists())
        self.assertTrue(UserActionLog.objects.filter(action_type=UserActionLog.ActionType.EMAIL_SENDING_CONTROL, title="Отправка временно включена").exists())

    @override_settings(
        EMAIL_SENDING_ENABLED=False,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=True,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["allowed@example.com"],
        SMTP_HOST="smtp.example.test",
    )
    def test_real_recipient_mode_allows_confirmed_email_outside_smtp_allowlist(self):
        email = self.make_confirmed(recipient_email="real.client@example.com")
        set_mail_sending_mode(
            actor=self.admin_user,
            sending_enabled=True,
            emergency_stop=False,
            minutes=10,
            reason="approved real send",
            recipient_policy=MailSendingControl.RecipientPolicy.REAL_RECIPIENTS,
        )

        queued = queue_confirmed_emails([email.pk], actor=self.admin_user)

        email.refresh_from_db()
        self.assertEqual(queued, 1)
        self.assertEqual(email.status, OutgoingEmail.Status.QUEUED)

    @override_settings(
        EMAIL_SENDING_ENABLED=False,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=True,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["allowed@example.com"],
        SMTP_HOST="smtp.example.test",
    )
    def test_test_only_mode_keeps_smtp_allowlist_enforced(self):
        email = self.make_confirmed(recipient_email="real.client@example.com")
        set_mail_sending_mode(
            actor=self.admin_user,
            sending_enabled=True,
            emergency_stop=False,
            minutes=10,
            reason="test only",
            recipient_policy=MailSendingControl.RecipientPolicy.TEST_ONLY,
        )

        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.admin_user)

        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=True)
    def test_staff_can_select_real_recipient_policy_without_logging_addresses(self):
        self.client.login(username="admin", password="password")

        response = self.client.post(
            reverse("communication_sending_mode"),
            {
                "action": "enable",
                "minutes": "10",
                "recipient_policy": MailSendingControl.RecipientPolicy.REAL_RECIPIENTS,
                "reason": "approved customer batch",
            },
        )

        self.assertRedirects(response, reverse("communication_sending_dashboard"))
        state = get_mail_sending_state()
        self.assertEqual(state.recipient_policy, MailSendingControl.RecipientPolicy.REAL_RECIPIENTS)
        log = UserActionLog.objects.get(action_type=UserActionLog.ActionType.EMAIL_SENDING_CONTROL)
        self.assertEqual(log.metadata["recipient_policy"], MailSendingControl.RecipientPolicy.REAL_RECIPIENTS)
        self.assertNotIn("@", str(log.metadata))

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=True)
    def test_non_staff_cannot_change_sending_mode(self):
        self.client.login(username="inna", password="password")

        response = self.client.post(reverse("communication_sending_mode"), {"action": "enable", "minutes": "10"})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(MailSendingControl.objects.exists())

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=True)
    def test_runtime_sending_mode_allows_queue_and_worker_until_window_expires(self):
        email = self.make_confirmed()
        set_mail_sending_mode(actor=self.admin_user, sending_enabled=True, emergency_stop=False, minutes=10, reason="test window")

        queued = queue_confirmed_emails([email.pk], actor=self.admin_user)
        processed = process_mail_queue_once(worker_id="runtime-control-worker", limit=1)

        email.refresh_from_db()
        self.assertEqual(queued, 1)
        self.assertEqual(processed, 1)
        self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
        self.assertEqual(len(LOCMEM_OUTBOX), 1)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_expired_runtime_window_blocks_processing(self):
        email = self.make_confirmed()
        control = set_mail_sending_mode(actor=self.admin_user, sending_enabled=True, emergency_stop=False, minutes=10, reason="expired")
        control.enabled_until = timezone.now() - timedelta(minutes=1)
        control.save(update_fields=["enabled_until", "updated_at"])

        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.admin_user)
        state = get_mail_sending_state()
        self.assertTrue(state.is_expired)
        self.assertFalse(state.sending_enabled)
        self.assertTrue(state.emergency_stop)

    def test_sending_dashboard_does_not_expose_other_curator_batches(self):
        own_batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        other_batch = EmailPreparationBatch.objects.create(created_by=self.admin_user)
        self.make_confirmed(batch=own_batch, recipient_email="own@example.com")
        create_email_draft(
            distribution=self.other,
            recipient_email="other@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.admin_user,
            preparation_batch=other_batch,
        )
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_sending_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"#{own_batch.pk}")
        self.assertNotContains(response, f"#{other_batch.pk}")
        self.assertNotContains(response, "other@example.com")

    def test_email_log_batch_filter_does_not_expose_other_curator_batch(self):
        other_batch = EmailPreparationBatch.objects.create(created_by=self.admin_user)
        other_email = create_email_draft(
            distribution=self.other,
            recipient_email="other@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.admin_user,
            preparation_batch=other_batch,
        )
        other_email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin_user)
        other_email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin_user)
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_email_list"), {"batch": other_batch.pk})

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["selected_batch"])
        self.assertContains(response, "Подготовка писем не найдена или недоступна.")
        self.assertNotContains(response, other_email.masked_recipient_email)

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="file")
    def test_default_email_sending_settings_are_safe(self):
        self.assertFalse(settings.EMAIL_SENDING_ENABLED)
        self.assertNotEqual(settings.EMAIL_BACKEND_MODE, "smtp")

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_queue_batch_view_requires_queue_permission(self):
        email = self.make_confirmed()
        self.client.login(username="inna", password="password")

        response = self.client.post(reverse("communication_queue_batch", args=[email.preparation_batch_id]))

        self.assertEqual(response.status_code, 403)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_queue_selected_view_queues_only_accessible_confirmed_email(self):
        permission = Permission.objects.get(codename="queue_test_email")
        self.curator_user.user_permissions.add(permission)
        own_email = self.make_confirmed()
        other_batch = EmailPreparationBatch.objects.create(created_by=self.admin_user)
        other_email = create_email_draft(
            distribution=self.other,
            recipient_email="other@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.admin_user,
            preparation_batch=other_batch,
        )
        other_email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin_user)
        other_email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin_user)
        self.client.login(username="inna", password="password")

        response = self.client.post(reverse("communication_queue_selected"), {"email_ids": [own_email.pk, other_email.pk]})

        self.assertEqual(response.status_code, 302)
        own_email.refresh_from_db()
        other_email.refresh_from_db()
        self.assertEqual(own_email.status, OutgoingEmail.Status.QUEUED)
        self.assertEqual(other_email.status, OutgoingEmail.Status.CONFIRMED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_email_list_single_queue_action_stays_in_email_log(self):
        email = self.make_confirmed()
        self.curator_user.user_permissions.add(Permission.objects.get(codename="queue_test_email"))
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_email_list"))

        self.assertContains(response, f'action="{reverse("communication_queue_selected")}"')
        self.assertNotContains(response, f'action="{reverse("communication_queue_batch", args=[email.preparation_batch_id])}"')

        post_response = self.client.post(reverse("communication_queue_selected"), {"email_ids": [email.pk]})

        self.assertRedirects(post_response, reverse("communication_email_list"))
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.QUEUED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=True)
    def test_queue_selected_emergency_stop_uses_sending_wording(self):
        email = self.make_confirmed()
        self.curator_user.user_permissions.add(Permission.objects.get(codename="queue_test_email"))
        self.client.login(username="inna", password="password")

        response = self.client.post(reverse("communication_queue_selected"), {"email_ids": [email.pk]}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Аварийная остановка почты включена. Новые письма не ставятся на отправку.")
        self.assertNotContains(response, "Новые письма в очередь не ставятся")
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_queued_email_can_be_cancelled_before_worker_claim(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)
        self.client.login(username="inna", password="password")

        response = self.client.post(reverse("communication_cancel_email", args=[email.pk]))

        self.assertEqual(response.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CANCELLED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_confirmed_email_can_be_held_cancelled_and_resumed_from_log(self):
        email = self.make_confirmed()
        self.client.login(username="inna", password="password")
        next_url = f"{reverse('communication_email_list')}?batch={email.preparation_batch_id}&status=confirmed"

        response = self.client.get(next_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Отложить")
        self.assertContains(response, "Отменить")

        response = self.client.post(reverse("communication_hold_email", args=[email.pk]), {"next": next_url})

        self.assertRedirects(response, next_url, fetch_redirect_response=False)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.HELD)
        self.assertEqual(email.held_from_status, OutgoingEmail.Status.CONFIRMED)
        self.assertIsNotNone(email.held_at)
        self.assertEqual(email.held_by, self.curator_user)
        self.assertTrue(UserActionLog.objects.filter(action_type=UserActionLog.ActionType.EMAIL_HELD, metadata__email_id=email.pk).exists())

        response = self.client.get(f"{reverse('communication_email_list')}?batch={email.preparation_batch_id}&status=held")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Возобновить")
        self.assertContains(response, "Отменить")

        response = self.client.post(reverse("communication_resume_email", args=[email.pk]), {"next": next_url})

        self.assertRedirects(response, next_url, fetch_redirect_response=False)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)
        self.assertEqual(email.held_from_status, "")
        self.assertIsNone(email.held_at)
        self.assertIsNone(email.held_by)
        self.assertTrue(UserActionLog.objects.filter(action_type=UserActionLog.ActionType.EMAIL_RESUMED, metadata__email_id=email.pk).exists())

        response = self.client.post(reverse("communication_cancel_email", args=[email.pk]), {"next": next_url})

        self.assertRedirects(response, next_url, fetch_redirect_response=False)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CANCELLED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_held_queued_email_resumes_to_confirmed_not_auto_queue(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)
        self.client.login(username="inna", password="password")

        self.client.post(reverse("communication_hold_email", args=[email.pk]))
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.HELD)
        self.assertEqual(email.held_from_status, OutgoingEmail.Status.QUEUED)
        self.assertIsNone(email.queued_at)
        self.assertEqual(process_mail_queue_once(worker_id="held-worker", limit=1), 0)

        self.client.post(reverse("communication_resume_email", args=[email.pk]))

        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)
        self.assertIsNone(email.queued_at)
        self.assertEqual(process_mail_queue_once(worker_id="held-worker", limit=1), 0)
        self.assertEqual(email.send_attempts.count(), 0)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False, MAIL_RETRY_DELAY_SECONDS=0)
    def test_held_temporary_failure_is_not_requeued_by_due_retry(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_path = Path(temp_dir) / "not-a-directory"
            bad_path.write_text("occupied", encoding="utf-8")
            email = self.make_confirmed()
            with override_settings(MAIL_FILE_OUTBOX_DIR=str(bad_path)):
                queue_confirmed_emails([email.pk], actor=self.curator_user)
                process_mail_queue_once(worker_id="file-worker", limit=1)

            email.refresh_from_db()
            first_attempt = email.send_attempts.get()
            self.assertEqual(email.status, OutgoingEmail.Status.TEMPORARY_FAILED)
            self.assertTrue(first_attempt.can_retry)

            self.client.login(username="inna", password="password")
            self.client.post(reverse("communication_hold_email", args=[email.pk]))

            email.refresh_from_db()
            first_attempt.refresh_from_db()
            self.assertEqual(email.status, OutgoingEmail.Status.HELD)
            self.assertEqual(email.held_from_status, OutgoingEmail.Status.TEMPORARY_FAILED)
            self.assertFalse(first_attempt.can_retry)
            self.assertIsNone(first_attempt.next_retry_at)
            with override_settings(MAIL_FILE_OUTBOX_DIR=str(Path(temp_dir) / "outbox")):
                self.assertEqual(process_mail_queue_once(worker_id="file-worker", limit=1), 0)
            self.assertEqual(email.send_attempts.count(), 1)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_curator_cannot_hold_foreign_portfolio_email_by_direct_url(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.admin_user)
        email = create_email_draft(
            distribution=self.other,
            recipient_email="other@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.admin_user,
            preparation_batch=batch,
        )
        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin_user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin_user)
        self.client.login(username="inna", password="password")

        response = self.client.post(reverse("communication_hold_email", args=[email.pk]))

        self.assertEqual(response.status_code, 404)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="smtp", MAIL_EMERGENCY_STOP=True)
    def test_email_list_shows_queue_dashboard_and_disabled_worker_state(self):
        self.make_confirmed()
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_email_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "queue-dashboard")
        self.assertContains(response, "Состояние отправки")
        self.assertContains(response, "Отправка остановлена")
        self.assertContains(response, "отправка не начнётся до снятия аварийной остановки")
        self.assertNotContains(response, ">Worker<")

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_email_list_explains_when_current_page_has_no_queueable_emails(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)
        self.curator_user.user_permissions.add(Permission.objects.get(codename="queue_test_email"))
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_email_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "На текущей странице нет писем в статусе")
        self.assertContains(response, "Недоступно")
        self.assertContains(response, "disabled")

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_email_list_uses_user_facing_queue_selection_copy(self):
        self.make_confirmed()
        self.curator_user.user_permissions.add(Permission.objects.get(codename="queue_test_email"))
        self.client.login(username="inna", password="password")

        response = self.client.get(reverse("communication_email_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Поставить подтверждённые письма на отправку")
        self.assertContains(response, "Выбрано: 0")
        self.assertContains(response, "data-email-selected-count")
        self.assertContains(response, "data-email-queue-submit")
        self.assertContains(response, "Это не подтверждает доставку")
        self.assertContains(response, "На отправку")
        self.assertNotContains(response, "Worker")

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=True, MAIL_WORKER_POLL_SECONDS=0)
    def test_persistent_mail_worker_starts_idle_when_sending_is_disabled(self):
        email = self.make_confirmed()
        out = StringIO()

        call_command("process_mail_queue", "--max-idle-cycles=1", stdout=out)

        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)
        self.assertIn("Mail worker started.", out.getvalue())
        self.assertIn("Mail worker stopped.", out.getvalue())

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False)
    def test_process_mail_queue_once_still_requires_enabled_sending(self):
        with self.assertRaises(CommandError):
            call_command("process_mail_queue", "--once", stdout=StringIO())

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_confirmed_email_can_be_queued_once(self):
        email = self.make_confirmed()

        queued = queue_confirmed_emails([email.pk, email.pk], actor=self.curator_user)

        email.refresh_from_db()
        self.assertEqual(queued, 1)
        self.assertEqual(email.status, OutgoingEmail.Status.QUEUED)
        self.assertIsNotNone(email.queued_at)

        second = queue_confirmed_emails([email.pk], actor=self.curator_user)
        self.assertEqual(second, 0)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_draft_and_previewed_cannot_be_queued(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        draft = self.make_draft(batch=batch)

        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([draft.pk], actor=self.curator_user)

        draft.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.curator_user)
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([draft.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_changed_confirmed_fingerprint_blocks_queue(self):
        email = self.make_confirmed()
        OutgoingEmail.objects.filter(pk=email.pk).update(subject_snapshot="Changed behind the form")
        email.refresh_from_db()

        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False, EMAIL_FROM_NAME="Baltikons")
    def test_once_worker_submits_locmem_mime_without_network(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)

        processed = process_mail_queue_once(worker_id="test-worker", limit=1)

        email.refresh_from_db()
        attempt = email.send_attempts.get()
        self.assertEqual(processed, 1)
        self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
        self.assertEqual(attempt.backend, "locmem")
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.SUBMITTED)
        self.assertEqual(len(LOCMEM_OUTBOX), 1)
        mime = LOCMEM_OUTBOX[0].decode("utf-8", errors="ignore")
        self.assertIn("Content-Type: multipart/alternative", mime)
        self.assertIn("Subject: Update for Own Client", mime)
        self.assertIn("From: Baltikons <baltikon@baltikon.lv>", mime)
        self.assertIn("To: client@example.com", mime)
        self.assertNotIn("\nCc:", mime)
        self.assertNotIn("\nBcc:", mime)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USERNAME=TEST_SMTP_USERNAME,
        SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["client@example.com"],
        EMAIL_FROM_NAME="Baltikons",
    )
    def test_smtp_backend_uses_mock_client_without_network(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)

        processed = process_mail_queue_once(worker_id="smtp-worker", limit=1)

        email.refresh_from_db()
        attempt = email.send_attempts.get()
        self.assertEqual(processed, 1)
        self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
        self.assertEqual(attempt.backend, "smtp")
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.SUBMITTED)
        self.assertEqual(attempt.smtp_response_code, 250)
        self.assertEqual(attempt.smtp_response, "OK")
        self.assertEqual(len(FakeSMTPClient.instances), 1)
        self.assertTrue(FakeSMTPClient.instances[0].started_tls)
        self.assertTrue(FakeSMTPClient.instances[0].logged_in)
        self.assertEqual(FakeSMTPClient.instances[0].sent_messages[0]["From"], "Baltikons <baltikon@baltikon.lv>")
        self.assertEqual(FakeSMTPClient.instances[0].sent_messages[0]["Reply-To"], "baltikon@baltikon.lv")

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=465,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=True,
        SMTP_TIMEOUT=5,
    )
    def test_smtp_tls_and_ssl_cannot_be_enabled_together(self):
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(
        EMAIL_SENDING_ENABLED=False,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
    )
    def test_smtp_disabled_sending_blocks_queue(self):
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=True,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
    )
    def test_smtp_emergency_stop_blocks_queue(self):
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["allowed@example.com"],
    )
    def test_smtp_allowlist_blocks_unlisted_recipient(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)
        self.assertEqual(len(FakeSMTPClient.instances), 0)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["client@example.com"],
        MAIL_MAX_PER_HOUR=10,
        MAIL_MAX_PER_DAY=10,
    )
    def test_smtp_processing_rechecks_stop_limits_snapshot_and_success_before_connection(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient

        stopped = self.make_confirmed()
        queue_confirmed_emails([stopped.pk], actor=self.curator_user)
        claim_next_queued_email(worker_id="smtp-worker")
        with override_settings(MAIL_EMERGENCY_STOP=True):
            attempt = process_email(stopped, worker_id="smtp-worker")
        stopped.refresh_from_db()
        self.assertEqual(stopped.status, OutgoingEmail.Status.PERMANENT_FAILED)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
        self.assertEqual(len(FakeSMTPClient.instances), 0)

        limited = self.make_confirmed()
        queue_confirmed_emails([limited.pk], actor=self.curator_user)
        claim_next_queued_email(worker_id="smtp-worker")
        with override_settings(MAIL_MAX_PER_HOUR=0, MAIL_MAX_PER_DAY=10):
            attempt = process_email(limited, worker_id="smtp-worker")
        limited.refresh_from_db()
        self.assertEqual(limited.status, OutgoingEmail.Status.PERMANENT_FAILED)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
        self.assertEqual(len(FakeSMTPClient.instances), 0)

        changed = self.make_confirmed()
        queue_confirmed_emails([changed.pk], actor=self.curator_user)
        claim_next_queued_email(worker_id="smtp-worker")
        OutgoingEmail.objects.filter(pk=changed.pk).update(subject_snapshot="Changed after queue")
        attempt = process_email(changed, worker_id="smtp-worker")
        changed.refresh_from_db()
        self.assertEqual(changed.status, OutgoingEmail.Status.PERMANENT_FAILED)
        self.assertIn("изменен", changed.last_error)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
        self.assertEqual(len(FakeSMTPClient.instances), 0)

        sent_before = self.make_confirmed()
        queue_confirmed_emails([sent_before.pk], actor=self.curator_user)
        claim_next_queued_email(worker_id="smtp-worker")
        EmailSendAttempt.objects.create(
            email=sent_before,
            attempt_number=99,
            backend="smtp",
            result=EmailSendAttempt.AttemptResult.SUBMITTED,
            status_before=OutgoingEmail.Status.SENDING,
            status_after=OutgoingEmail.Status.SUBMITTED,
        )
        attempt = process_email(sent_before, worker_id="smtp-worker")
        sent_before.refresh_from_db()
        self.assertEqual(sent_before.status, OutgoingEmail.Status.PERMANENT_FAILED)
        self.assertIn("успешная попытка", sent_before.last_error)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
        self.assertEqual(len(FakeSMTPClient.instances), 0)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USERNAME=TEST_SMTP_USERNAME,
        SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["client@example.com"],
    )
    def test_smtp_4xx_is_temporary_and_5xx_is_permanent(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)
        claim_next_queued_email(worker_id="smtp-worker")
        FakeSMTPClient.behavior = "smtp_450"
        attempt = process_email(email, worker_id="smtp-worker")
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.TEMPORARY_FAILED)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.TEMPORARY_FAILED)
        self.assertEqual(attempt.smtp_response_code, 450)
        self.assertIn("mailbox busy", attempt.smtp_response)
        self.assertTrue(attempt.can_retry)

        retry_email(email, actor=self.curator_user)
        claim_next_queued_email(worker_id="smtp-worker")
        FakeSMTPClient.behavior = "smtp_550"
        attempt = process_email(email, worker_id="smtp-worker")
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.PERMANENT_FAILED)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
        self.assertEqual(attempt.smtp_response_code, 550)
        self.assertIn("mailbox rejected", attempt.smtp_response)
        self.assertFalse(attempt.can_retry)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USERNAME=TEST_SMTP_USERNAME,
        SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["client@example.com"],
    )
    def test_smtp_auth_error_is_permanent_and_sanitized(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        FakeSMTPClient.behavior = "auth"
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)

        process_mail_queue_once(worker_id="smtp-worker", limit=1)

        email.refresh_from_db()
        attempt = email.send_attempts.get()
        self.assertEqual(email.status, OutgoingEmail.Status.PERMANENT_FAILED)
        self.assertNotIn(TEST_SMTP_PASSWORD_MARKER, attempt.sanitized_error)
        self.assertNotIn(TEST_SMTP_USERNAME, attempt.sanitized_error)
        self.assertNotIn(TEST_SMTP_PASSWORD_MARKER, attempt.smtp_response)
        self.assertNotIn(TEST_SMTP_USERNAME, attempt.smtp_response)
        self.assertNotIn(TEST_SMTP_PASSWORD_MARKER, email.last_error)
        self.assertNotIn(TEST_SMTP_USERNAME, email.last_error)
        self.assertFalse(attempt.can_retry)
        serialized_logs = "\n".join(
            f"{item.description} {item.metadata}"
            for item in UserActionLog.objects.filter(action_type=UserActionLog.ActionType.EMAIL_FAILED)
        )
        self.assertNotIn(TEST_SMTP_PASSWORD_MARKER, serialized_logs)
        self.assertNotIn(TEST_SMTP_USERNAME, serialized_logs)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["client@example.com"],
    )
    def test_smtp_unknown_submission_is_terminal_without_retry(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        FakeSMTPClient.behavior = "unknown"
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)

        process_mail_queue_once(worker_id="smtp-worker", limit=1)

        email.refresh_from_db()
        attempt = email.send_attempts.get()
        self.assertEqual(email.status, OutgoingEmail.Status.SUBMISSION_UNKNOWN)
        self.assertEqual(email.user_status_label, "Результат отправки неизвестен")
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.SUBMISSION_UNKNOWN)
        self.assertFalse(attempt.can_retry)
        self.assertFalse(email.delivery_events.exists())
        with self.assertRaises(PermissionDenied):
            retry_email(email, actor=self.curator_user, acknowledge_unknown_risk=True)
        retry_permission = Permission.objects.get(codename="retry_test_email")
        self.admin_user.user_permissions.add(retry_permission)
        with self.assertRaises(MailQueueError):
            retry_email(email, actor=self.admin_user)

        processed_again = process_mail_queue_once(worker_id="test-worker", limit=1)
        email.refresh_from_db()
        self.assertEqual(processed_again, 0)
        self.assertEqual(email.status, OutgoingEmail.Status.SUBMISSION_UNKNOWN)
        self.assertEqual(email.send_attempts.count(), 1)

        retry_email(email, actor=self.admin_user, acknowledge_unknown_risk=True)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.QUEUED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False)
    def test_file_backend_writes_unique_eml_and_sha256(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(MAIL_FILE_OUTBOX_DIR=temp_dir):
                email = self.make_confirmed()
                queue_confirmed_emails([email.pk], actor=self.curator_user)
                process_mail_queue_once(worker_id="file-worker", limit=1)

                email.refresh_from_db()
                attempt = email.send_attempts.get()
                artifact = Path(attempt.artifact_path)
                self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
                self.assertTrue(artifact.exists())
                self.assertEqual(artifact.suffix, ".eml")
                self.assertEqual(len(attempt.mime_sha256), 64)
                self.assertIn("multipart/alternative", artifact.read_text(encoding="utf-8", errors="ignore"))

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="smtp", MAIL_EMERGENCY_STOP=False)
    def test_smtp_backend_is_blocked_in_block_c(self):
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="unknown", MAIL_EMERGENCY_STOP=False)
    def test_unknown_backend_is_blocked_in_block_c(self):
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=True)
    def test_emergency_stop_blocks_queue(self):
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=False, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_disabled_mode_blocks_queue(self):
        email = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False, MAIL_MAX_PER_CONFIRMATION_BATCH=1)
    def test_batch_limit_is_enforced_server_side(self):
        first = self.make_confirmed()
        second = self.make_confirmed()
        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([first.pk, second.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False, MAIL_MAX_PER_HOUR=1)
    def test_hourly_limit_is_enforced_server_side(self):
        existing = self.make_confirmed()
        OutgoingEmail.objects.filter(pk=existing.pk).update(queued_at=timezone.now())
        email = self.make_confirmed()

        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False, MAIL_MAX_PER_DAY=1)
    def test_daily_limit_is_enforced_server_side(self):
        existing = self.make_confirmed()
        OutgoingEmail.objects.filter(pk=existing.pk).update(queued_at=timezone.now())
        email = self.make_confirmed()

        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_curator_cannot_queue_foreign_portfolio_email(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.admin_user)
        from updates.email_preparation import create_email_draft

        email = create_email_draft(
            distribution=self.other,
            recipient_email="other@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.admin_user,
            preparation_batch=batch,
        )
        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin_user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin_user)

        with self.assertRaises(Exception):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False)
    def test_public_file_outbox_path_is_rejected(self):
        email = self.make_confirmed()
        public_path = str(Path(__file__).resolve().parents[2] / "media")
        with override_settings(MAIL_FILE_OUTBOX_DIR=public_path):
            queue_confirmed_emails([email.pk], actor=self.curator_user)
            process_mail_queue_once(worker_id="file-worker", limit=1)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.PERMANENT_FAILED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_submitted_email_cannot_be_retried(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)
        process_mail_queue_once(worker_id="test-worker", limit=1)
        email.refresh_from_db()
        with self.assertRaises(MailQueueError):
            retry_email(email, actor=self.curator_user)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False, MAIL_MAX_ATTEMPTS=1)
    def test_retry_limit_moves_temporary_error_to_permanent_failed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_path = Path(temp_dir) / "not-a-directory"
            bad_path.write_text("occupied", encoding="utf-8")
            email = self.make_confirmed()
            with override_settings(MAIL_FILE_OUTBOX_DIR=str(bad_path)):
                queue_confirmed_emails([email.pk], actor=self.curator_user)
                process_mail_queue_once(worker_id="file-worker", limit=1)

        email.refresh_from_db()
        attempt = email.send_attempts.get()
        self.assertEqual(email.status, OutgoingEmail.Status.PERMANENT_FAILED)
        self.assertFalse(attempt.can_retry)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False, MAIL_RETRY_DELAY_SECONDS=0)
    def test_temporary_file_error_can_be_retried_until_limit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_path = Path(temp_dir) / "not-a-directory"
            bad_path.write_text("occupied", encoding="utf-8")
            good_dir = Path(temp_dir) / "outbox"
            email = self.make_confirmed()
            with override_settings(MAIL_FILE_OUTBOX_DIR=str(bad_path)):
                queue_confirmed_emails([email.pk], actor=self.curator_user)
                process_mail_queue_once(worker_id="file-worker", limit=1)
            email.refresh_from_db()
            self.assertEqual(email.status, OutgoingEmail.Status.TEMPORARY_FAILED)
            self.assertTrue(email.send_attempts.get().can_retry)

            with override_settings(MAIL_FILE_OUTBOX_DIR=str(good_dir)):
                retry_email(email, actor=self.curator_user)
                process_mail_queue_once(worker_id="file-worker", limit=1)
            email.refresh_from_db()
            self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
            self.assertEqual(email.send_attempts.count(), 2)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False, MAIL_RETRY_DELAY_SECONDS=300)
    def test_worker_requeues_due_temporary_failure_without_manual_retry(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_path = Path(temp_dir) / "not-a-directory"
            bad_path.write_text("occupied", encoding="utf-8")
            good_dir = Path(temp_dir) / "outbox"
            email = self.make_confirmed()
            with override_settings(MAIL_FILE_OUTBOX_DIR=str(bad_path)):
                queue_confirmed_emails([email.pk], actor=self.curator_user)
                process_mail_queue_once(worker_id="file-worker", limit=1)

            email.refresh_from_db()
            first_attempt = email.send_attempts.get()
            self.assertEqual(email.status, OutgoingEmail.Status.TEMPORARY_FAILED)
            self.assertTrue(first_attempt.can_retry)
            EmailSendAttempt.objects.filter(pk=first_attempt.pk).update(next_retry_at=timezone.now() - timedelta(seconds=1))

            with override_settings(MAIL_FILE_OUTBOX_DIR=str(good_dir)):
                processed = process_mail_queue_once(worker_id="file-worker", limit=1)

            email.refresh_from_db()
            first_attempt.refresh_from_db()
            self.assertEqual(processed, 1)
            self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
            self.assertFalse(first_attempt.can_retry)
            self.assertEqual(email.send_attempts.count(), 2)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="file", MAIL_EMERGENCY_STOP=False, MAIL_RETRY_DELAY_SECONDS=300)
    def test_worker_does_not_requeue_temporary_failure_before_retry_time(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_path = Path(temp_dir) / "not-a-directory"
            bad_path.write_text("occupied", encoding="utf-8")
            good_dir = Path(temp_dir) / "outbox"
            email = self.make_confirmed()
            with override_settings(MAIL_FILE_OUTBOX_DIR=str(bad_path)):
                queue_confirmed_emails([email.pk], actor=self.curator_user)
                process_mail_queue_once(worker_id="file-worker", limit=1)

            with override_settings(MAIL_FILE_OUTBOX_DIR=str(good_dir)):
                processed = process_mail_queue_once(worker_id="file-worker", limit=1)

            email.refresh_from_db()
            self.assertEqual(processed, 0)
            self.assertEqual(email.status, OutgoingEmail.Status.TEMPORARY_FAILED)
            self.assertEqual(email.send_attempts.count(), 1)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False, MAIL_STALE_SENDING_SECONDS=60)
    def test_worker_marks_stale_sending_attempt_as_submission_unknown(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)
        claimed = claim_next_queued_email(worker_id="stale-worker")
        attempt = EmailSendAttempt.objects.create(
            email=claimed,
            attempt_number=1,
            backend="locmem",
            worker_id="stale-worker",
            status_before=OutgoingEmail.Status.SENDING,
            status_after=OutgoingEmail.Status.SENDING,
            started_at=timezone.now() - timedelta(seconds=120),
        )

        processed = process_mail_queue_once(worker_id="recovery-worker", limit=1)

        email.refresh_from_db()
        attempt.refresh_from_db()
        self.assertEqual(processed, 0)
        self.assertEqual(email.status, OutgoingEmail.Status.SUBMISSION_UNKNOWN)
        self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.SUBMISSION_UNKNOWN)
        self.assertFalse(attempt.can_retry)
        self.assertEqual(email.send_attempts.count(), 1)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False, MAIL_STALE_SENDING_SECONDS=300)
    def test_worker_does_not_touch_recent_sending_attempt(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)
        claimed = claim_next_queued_email(worker_id="active-worker")
        EmailSendAttempt.objects.create(
            email=claimed,
            attempt_number=1,
            backend="locmem",
            worker_id="active-worker",
            status_before=OutgoingEmail.Status.SENDING,
            status_after=OutgoingEmail.Status.SENDING,
        )

        processed = process_mail_queue_once(worker_id="other-worker", limit=1)

        email.refresh_from_db()
        self.assertEqual(processed, 0)
        self.assertEqual(email.status, OutgoingEmail.Status.SENDING)
        self.assertEqual(email.send_attempts.get().result, EmailSendAttempt.AttemptResult.STARTED)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_two_workers_do_not_claim_same_email(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)

        first = claim_next_queued_email(worker_id="worker-a")
        second = claim_next_queued_email(worker_id="worker-b")

        self.assertEqual(first.pk, email.pk)
        self.assertIsNone(second)
        process_email_count = process_mail_queue_once(worker_id="worker-b", limit=1)
        self.assertEqual(process_email_count, 0)
        first.refresh_from_db()
        self.assertEqual(first.status, OutgoingEmail.Status.SENDING)
        self.assertEqual(first.send_attempts.count(), 0)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_emergency_stop_does_not_take_existing_queue_or_create_duplicate_after_resume(self):
        email = self.make_confirmed()
        queue_confirmed_emails([email.pk], actor=self.curator_user)

        with override_settings(MAIL_EMERGENCY_STOP=True):
            with self.assertRaises(MailQueueError):
                process_mail_queue_once(worker_id="stopped-worker", limit=1)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.QUEUED)
        self.assertEqual(email.send_attempts.count(), 0)

        processed = process_mail_queue_once(worker_id="resumed-worker", limit=1)
        email.refresh_from_db()
        self.assertEqual(processed, 1)
        self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
        self.assertEqual(email.send_attempts.count(), 1)

        processed_again = process_mail_queue_once(worker_id="resumed-worker", limit=1)
        self.assertEqual(processed_again, 0)
        self.assertEqual(email.send_attempts.count(), 1)


class DeliveryEventTests(TestCase):
    def setUp(self):
        self.curator_user = get_user_model().objects.create_user(username="inna-delivery", password="password")
        self.admin_user = get_user_model().objects.create_user(username="admin-delivery", password="password", is_staff=True)
        self.own = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Own Client",
            curator_code="16",
            curator_name="Inna",
            email="client@example.com",
        )
        CuratorAccount.objects.update_or_create(code="16", defaults={"display_name": "Inna", "user": self.curator_user})
        self.channel = EmailChannel.objects.create(
            name="Delivery channel",
            env_prefix="DELIVERY",
            is_active=True,
            from_name="Baltikons",
            from_email="baltikon@baltikon.lv",
            reply_to_email="baltikon@baltikon.lv",
        )
        template = EmailTemplate.objects.create(
            name="Delivery template",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Update for {{ client_name }}",
            html_body="<p>Hello {{ client_name }}</p>",
            text_body="Hello {{ client_name }}",
        )
        self.template_version = template.create_version(created_by=self.admin_user)
        digest = UpdateDigest.objects.create(
            title="Digest",
            update_period="July",
            html_body="<p>Digest</p>",
            text_body="Digest",
            status=UpdateDigest.DigestStatus.ACTIVE,
        )
        self.digest_version = digest.create_version(created_by=self.admin_user)

    def make_draft(self):
        from updates.email_preparation import create_email_draft

        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        return create_email_draft(
            distribution=self.own,
            recipient_email="client@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.curator_user,
            preparation_batch=batch,
        )

    def make_confirmed(self):
        email = self.make_draft()
        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.curator_user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.curator_user)
        return email

    def make_submitted_email(self):
        email = self.make_confirmed()
        email.transition_to(OutgoingEmail.Status.QUEUED, actor=self.curator_user)
        email.transition_to(OutgoingEmail.Status.SENDING)
        email.transition_to(OutgoingEmail.Status.SUBMITTED)
        return email

    def event(self, email, event_type, **kwargs):
        return NormalizedDeliveryEvent(
            provider="brevo",
            event_type=event_type,
            correlation_token=email.correlation_token if email else kwargs.pop("correlation_token", "unknown-token"),
            occurred_at=kwargs.pop("occurred_at", timezone.now()),
            provider_event_id=kwargs.pop("provider_event_id", f"{event_type}-event"),
            provider_message_id=kwargs.pop("provider_message_id", "provider-message"),
            reason=kwargs.pop("reason", "safe reason"),
        )

    def test_correlation_token_is_unique_opaque_and_immutable_after_confirmation(self):
        first = self.make_confirmed()
        second = self.make_confirmed()

        self.assertNotEqual(first.correlation_token, second.correlation_token)
        self.assertGreaterEqual(len(first.correlation_token), 32)
        self.assertNotIn(first.recipient_email.split("@")[0], first.correlation_token)
        self.assertNotIn(first.distribution.distr_no, first.correlation_token)
        self.assertNotIn(first.distribution.client_title, first.correlation_token)

        third = self.make_confirmed()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OutgoingEmail.objects.filter(pk=third.pk).update(correlation_token=first.correlation_token)

        with self.assertRaises(ValidationError):
            first.correlation_token = "changed-token"
            first.save()

    def test_mime_contains_x_mailin_custom_without_personal_data(self):
        email = self.make_confirmed()
        mime = build_mime_message(email).decode("utf-8", errors="ignore")

        self.assertIn("X-Mailin-custom:", mime)
        self.assertIn(email.correlation_token, mime)
        header = mime.split("X-Mailin-custom:", 1)[1].splitlines()[0]
        self.assertNotIn(email.recipient_email, header)
        self.assertNotIn(email.distribution.distr_no, header)
        self.assertNotIn(str(email.distribution_id), header)
        self.assertNotIn(email.distribution.client_title, header)

    def test_supported_brevo_events_update_delivery_state(self):
        expectations = {
            "delivered": OutgoingEmail.DeliveryStatus.DELIVERED,
            "soft_bounce": OutgoingEmail.DeliveryStatus.DELAYED,
            "deferred": OutgoingEmail.DeliveryStatus.DELAYED,
            "hard_bounce": OutgoingEmail.DeliveryStatus.HARD_BOUNCED,
            "invalid_email": OutgoingEmail.DeliveryStatus.INVALID,
            "blocked": OutgoingEmail.DeliveryStatus.BLOCKED,
            "spam": OutgoingEmail.DeliveryStatus.COMPLAINED,
            "error": OutgoingEmail.DeliveryStatus.DELAYED,
        }
        for event_type, status in expectations.items():
            email = self.make_submitted_email()
            event, created = process_delivery_event(self.event(email, event_type, provider_event_id=f"{event_type}-{email.pk}"))
            email.refresh_from_db()

            self.assertTrue(created)
            self.assertEqual(event.delivery_status, status)
            self.assertEqual(email.delivery_status, status)
            self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)

    def test_repeated_event_is_idempotent(self):
        email = self.make_submitted_email()
        payload = self.event(email, "delivered", provider_event_id="same-event")

        first, created_first = process_delivery_event(payload)
        second, created_second = process_delivery_event(payload)

        self.assertTrue(created_first)
        self.assertFalse(created_second)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(EmailDeliveryEvent.objects.count(), 1)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EmailDeliveryEvent.objects.create(
                    email=email,
                    event_type="delivered",
                    delivery_status=OutgoingEmail.DeliveryStatus.DELIVERED,
                    event_fingerprint=first.event_fingerprint,
                    match_status=EmailDeliveryEvent.MatchStatus.MATCHED,
                    occurred_at=timezone.now(),
                )

    def test_out_of_order_deferred_then_delivered_and_late_deferred(self):
        email = self.make_submitted_email()
        now = timezone.now()

        process_delivery_event(self.event(email, "deferred", occurred_at=now, provider_event_id="deferred-1"))
        email.refresh_from_db()
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.DELAYED)

        process_delivery_event(self.event(email, "delivered", occurred_at=now + timedelta(minutes=5), provider_event_id="delivered-1"))
        email.refresh_from_db()
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.DELIVERED)

        process_delivery_event(self.event(email, "deferred", occurred_at=now + timedelta(minutes=1), provider_event_id="late-deferred"))
        email.refresh_from_db()
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.DELIVERED)
        self.assertEqual(email.delivery_events.count(), 3)

    def test_conflicting_event_after_delivered_is_kept_for_review(self):
        email = self.make_submitted_email()
        process_delivery_event(self.event(email, "delivered", provider_event_id="delivered"))

        conflict, created = process_delivery_event(self.event(email, "hard_bounce", provider_event_id="hard-after-delivered"))
        email.refresh_from_db()

        self.assertTrue(created)
        self.assertTrue(conflict.requires_review)
        self.assertTrue(email.delivery_requires_review)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.DELIVERED)
        self.assertEqual(email.delivery_events.count(), 2)

    def test_unknown_token_is_stored_without_changing_any_email(self):
        email = self.make_submitted_email()
        event, created = process_delivery_event(
            NormalizedDeliveryEvent(
                provider="brevo",
                event_type="delivered",
                correlation_token="unknown-token",
                occurred_at=timezone.now(),
                provider_event_id="unknown",
                provider_message_id="safe-provider-id",
                reason=f"safe reason for {email.recipient_email} and {email.subject_snapshot}",
            )
        )
        email.refresh_from_db()

        self.assertTrue(created)
        self.assertIsNone(event.email)
        self.assertEqual(event.match_status, EmailDeliveryEvent.MatchStatus.UNMATCHED)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.PENDING)

    def test_suppression_for_hard_invalid_and_spam_but_not_blocked(self):
        for event_type in ["hard_bounce", "invalid_email", "spam"]:
            email = self.make_submitted_email()
            process_delivery_event(self.event(email, event_type, provider_event_id=f"suppress-{event_type}-{email.pk}"))
            self.assertTrue(EmailSuppression.objects.filter(recipient_email=email.recipient_email, is_active=True).exists())

        EmailSuppression.objects.all().delete()
        blocked = self.make_submitted_email()
        process_delivery_event(self.event(blocked, "blocked", provider_event_id="blocked-no-suppression"))
        self.assertFalse(EmailSuppression.objects.filter(recipient_email=blocked.recipient_email, is_active=True).exists())

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_unsubscribed_is_review_event_without_suppression_or_queue_block(self):
        email = self.make_submitted_email()
        event, created = process_delivery_event(self.event(email, "unsubscribed", provider_event_id="unsubscribed-review"))
        email.refresh_from_db()

        self.assertTrue(created)
        self.assertEqual(event.event_type, "unsubscribed")
        self.assertTrue(event.requires_review)
        self.assertTrue(email.delivery_requires_review)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.PENDING)
        self.assertFalse(EmailSuppression.objects.filter(recipient_email=email.recipient_email, is_active=True).exists())

        future_email = self.make_confirmed()
        queued = queue_confirmed_emails([future_email.pk], actor=self.curator_user)
        self.assertEqual(queued, 1)

    def test_unsubscribed_after_delivered_does_not_downgrade_delivery(self):
        email = self.make_submitted_email()
        process_delivery_event(self.event(email, "delivered", provider_event_id="delivered-before-unsubscribe"))

        event, created = process_delivery_event(self.event(email, "unsubscribed", provider_event_id="unsubscribed-after-delivered"))
        email.refresh_from_db()

        self.assertTrue(created)
        self.assertTrue(event.requires_review)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.DELIVERED)
        self.assertTrue(email.delivery_requires_review)

    def test_suppression_normalizes_email_case(self):
        suppression = EmailSuppression.objects.create(recipient_email="CLIENT@Example.COM", reason=EmailSuppression.Reason.HARD_BOUNCE)
        suppression.refresh_from_db()

        self.assertEqual(suppression.recipient_email, "client@example.com")
        self.assertTrue(is_email_suppressed("client@example.com"))
        self.assertTrue(is_email_suppressed("CLIENT@example.COM"))

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_suppressed_address_cannot_be_queued(self):
        email = self.make_confirmed()
        EmailSuppression.objects.create(recipient_email=email.recipient_email, reason=EmailSuppression.Reason.HARD_BOUNCE)

        with self.assertRaises(MailQueueError):
            queue_confirmed_emails([email.pk], actor=self.curator_user)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST="client@example.com",
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USERNAME=TEST_SMTP_USERNAME,
        SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
    )
    def test_suppressed_address_blocks_before_smtp_connection(self):
        email = self.make_confirmed()
        EmailSuppression.objects.create(recipient_email=email.recipient_email, reason=EmailSuppression.Reason.HARD_BOUNCE)
        email.transition_to(OutgoingEmail.Status.QUEUED, actor=self.curator_user)
        FakeSMTPClient.instances.clear()
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        self.addCleanup(setattr, email_queue, "SMTP_CLIENT_FACTORY", None)

        with self.assertRaises(MailQueueError):
            process_email(email)

        self.assertEqual(FakeSMTPClient.instances, [])

    def test_lift_suppression_requires_permission_and_reason(self):
        suppression = EmailSuppression.objects.create(recipient_email="blocked@example.com", reason=EmailSuppression.Reason.SPAM)

        with self.assertRaises(PermissionDenied):
            lift_email_suppression(suppression, actor=self.curator_user, reason="checked")
        permission = Permission.objects.get(codename="lift_email_suppression")
        self.admin_user.user_permissions.add(permission)
        with self.assertRaises(ValidationError):
            lift_email_suppression(suppression, actor=self.admin_user, reason="")

        lift_email_suppression(suppression, actor=self.admin_user, reason="manual review completed")
        suppression.refresh_from_db()
        self.assertFalse(suppression.is_active)
        self.assertTrue(UserActionLog.objects.filter(action_type=UserActionLog.ActionType.EMAIL_SUPPRESSION_CHANGED).exists())

    def test_marketing_events_are_ignored(self):
        email = self.make_submitted_email()
        for event_type in ["opened", "unique_opened", "click"]:
            event, created = process_brevo_delivery_event({"event": event_type, "correlation_token": email.correlation_token})
            self.assertIsNone(event)
            self.assertFalse(created)
        email.refresh_from_db()
        self.assertEqual(EmailDeliveryEvent.objects.count(), 0)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.PENDING)

    def test_client_action_log_shows_only_delivered_email_contact_summary(self):
        email = self.make_submitted_email()
        process_delivery_event(self.event(email, "delivered"))
        UserActionLog.objects.create(
            actor=self.curator_user,
            distribution=self.own,
            action_type=UserActionLog.ActionType.EMAIL_CONFIRMED,
            title="Письмо подтверждено",
        )
        UserActionLog.objects.create(
            actor=self.curator_user,
            distribution=self.own,
            action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT,
            title="Получено событие доставки письма",
            metadata={"event_type": "deferred", "delivery_status": OutgoingEmail.DeliveryStatus.DELAYED},
        )
        self.admin_user.is_superuser = True
        self.admin_user.save(update_fields=["is_superuser"])
        self.client.login(username="admin-delivery", password="password")

        response = self.client.get(reverse("distribution_detail", args=[self.own.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"Доставлено: {email.masked_recipient_email} · Мягкое напоминание")
        self.assertNotContains(response, "Письмо подтверждено")
        self.assertNotContains(response, "Получено событие доставки письма")
        delivery_log = UserActionLog.objects.get(action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT, metadata__event_type="delivered")
        self.assertEqual(delivery_log.metadata["recipient"], email.masked_recipient_email)
        self.assertEqual(delivery_log.metadata["template_kind"], EmailTemplate.TemplateKind.SOFT_REMINDER)

    def test_technical_mail_log_is_staff_only_and_shows_attempts_and_events(self):
        email = self.make_submitted_email()
        EmailSendAttempt.objects.create(
            email=email,
            attempt_number=1,
            backend="smtp",
            result=EmailSendAttempt.AttemptResult.SUBMITTED,
            status_before=OutgoingEmail.Status.SENDING,
            status_after=OutgoingEmail.Status.SUBMITTED,
            smtp_response_code=250,
        )
        UserActionLog.objects.create(
            actor=self.admin_user,
            action_type=UserActionLog.ActionType.EMAIL_SENDING_CONTROL,
            title="Отправка временно включена",
            metadata={"sending_enabled": True, "minutes": 10},
        )
        process_delivery_event(self.event(email, "delivered", provider_event_id="technical-log-delivered"))

        self.client.login(username="inna-delivery", password="password")
        curator_response = self.client.get(reverse("communication_technical_log"))
        self.assertEqual(curator_response.status_code, 403)

        self.client.login(username="admin-delivery", password="password")
        response = self.client.get(reverse("communication_technical_log"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Технический журнал писем")
        self.assertContains(response, "Режим отправки")
        self.assertContains(response, "Отправка временно включена")
        self.assertContains(response, "10 мин.")
        self.assertContains(response, "SMTP-попытки")
        self.assertContains(response, "Webhook-события доставки")
        self.assertContains(response, "smtp")
        self.assertContains(response, "250")
        self.assertContains(response, "Доставлено")
        self.assertContains(response, email.masked_recipient_email)
        self.assertNotContains(response, email.recipient_email)

    @override_settings(SMTP_USERNAME=TEST_SMTP_USERNAME, SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER)
    def test_delivery_logs_do_not_store_secrets_or_full_payload(self):
        email = self.make_submitted_email()
        event, created = process_brevo_delivery_event(
            {
                "event": "hard_bounce",
                "correlation_token": email.correlation_token,
                "event_id": "safe-id",
                "message-id": "provider-safe-id",
                "reason": f"bad address {TEST_SMTP_USERNAME} {TEST_SMTP_PASSWORD_MARKER} client@example.com 192.0.2.15 " + ("x" * 1500),
                "provider_headers": {"redacted": "header-marker"},
            }
        )

        self.assertTrue(created)
        self.assertLessEqual(len(event.reason), 1000)
        self.assertNotIn(TEST_SMTP_USERNAME, event.reason)
        self.assertNotIn(TEST_SMTP_PASSWORD_MARKER, event.reason)
        self.assertNotIn("client@example.com", event.reason)
        self.assertNotIn("192.0.2.15", event.reason)
        self.assertNotIn("provider_headers", event.metadata)
        self.assertNotIn("header-marker", str(event.metadata))
        self.assertNotIn(TEST_SMTP_PASSWORD_MARKER, str(UserActionLog.objects.filter(action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT).values_list("metadata", flat=True).first()))


class BrevoWebhookEndpointTests(TestCase):
    webhook_url = reverse("brevo_transactional_webhook")
    webhook_username = "brevo-webhook-user"
    webhook_password = "brevo-webhook-password"

    def setUp(self):
        self.curator_user = get_user_model().objects.create_user(username="webhook-curator", password="password")
        self.distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Webhook Client",
            curator_code="16",
            curator_name="Inna",
            email="client@example.com",
        )
        CuratorAccount.objects.update_or_create(code="16", defaults={"display_name": "Inna", "user": self.curator_user})
        self.channel = EmailChannel.objects.create(
            name="Webhook channel",
            env_prefix="WEBHOOK",
            is_active=True,
            from_name="Baltikons",
            from_email="baltikon@baltikon.lv",
            reply_to_email="baltikon@baltikon.lv",
        )
        template = EmailTemplate.objects.create(
            name="Webhook template",
            kind=EmailTemplate.TemplateKind.SOFT_REMINDER,
            subject="Webhook update",
            html_body="<p>Hello</p>",
            text_body="Hello",
        )
        self.template_version = template.create_version(created_by=self.curator_user)
        digest = UpdateDigest.objects.create(
            title="Webhook digest",
            update_period="July",
            html_body="<p>Digest</p>",
            text_body="Digest",
            status=UpdateDigest.DigestStatus.ACTIVE,
        )
        self.digest_version = digest.create_version(created_by=self.curator_user)

    def auth_header(self, username=None, password=None):
        import base64

        credentials = f"{username if username is not None else self.webhook_username}:{password if password is not None else self.webhook_password}"
        return "Basic " + base64.b64encode(credentials.encode("utf-8")).decode("ascii")

    def post_json(self, payload, **extra):
        headers = {"HTTP_AUTHORIZATION": self.auth_header()}
        headers.update(extra)
        return self.client.post(self.webhook_url, data=json.dumps(payload), content_type="application/json", **headers)

    def post_raw_json(self, body, **extra):
        headers = {"HTTP_AUTHORIZATION": self.auth_header()}
        headers.update(extra)
        return self.client.generic("POST", self.webhook_url, data=body, content_type="application/json", **headers)

    def make_submitted_email(self):
        from updates.email_preparation import create_email_draft

        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = create_email_draft(
            distribution=self.distribution,
            recipient_email="client@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.curator_user,
            preparation_batch=batch,
        )
        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.curator_user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.curator_user)
        email.transition_to(OutgoingEmail.Status.QUEUED, actor=self.curator_user)
        email.transition_to(OutgoingEmail.Status.SENDING)
        email.transition_to(OutgoingEmail.Status.SUBMITTED)
        return email

    def payload(self, email, event="delivered", **overrides):
        data = {
            "event": event,
            "X-Mailin-custom": json.dumps({"correlation_token": email.correlation_token}),
            "message-id": "provider-message-safe",
            "event_id": f"provider-event-{event}",
            "date": timezone.now().isoformat(),
            "reason": "safe reason",
        }
        data.update(overrides)
        return data

    def enabled_settings(self, **overrides):
        defaults = {
            "BREVO_WEBHOOK_ENABLED": True,
            "BREVO_WEBHOOK_USERNAME": self.webhook_username,
            "BREVO_WEBHOOK_PASSWORD": self.webhook_password,
            "BREVO_WEBHOOK_MAX_BODY_BYTES": 65536,
        }
        defaults.update(overrides)
        return override_settings(**defaults)

    def test_endpoint_is_disabled_by_default(self):
        response = self.client.post(self.webhook_url, data="{}", content_type="application/json")

        self.assertEqual(response.status_code, 404)

    def test_basic_auth_required_and_safe_for_missing_malformed_and_wrong_credentials(self):
        import base64

        with self.enabled_settings():
            missing = self.client.post(self.webhook_url, data="{}", content_type="application/json")
            malformed = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION="Basic not-base64")
            unknown_scheme = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION=self.auth_header().replace("Basic", "Bearer", 1))
            extra_parts = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION=self.auth_header() + " extra")
            invalid_utf8 = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"\xff\xfe").decode("ascii"))
            wrong_user = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION=self.auth_header(username="other"))
            wrong_password = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION=self.auth_header(password="other"))

        responses = [missing, malformed, unknown_scheme, extra_parts, invalid_utf8, wrong_user, wrong_password]
        self.assertTrue(all(response.status_code == 401 for response in responses))
        self.assertEqual({response.content for response in responses}, {b"Unauthorized"})

    def test_empty_or_invalid_webhook_credentials_keep_endpoint_closed(self):
        with self.enabled_settings(BREVO_WEBHOOK_USERNAME="", BREVO_WEBHOOK_PASSWORD=""):
            empty = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION="Basic Og==")
        with self.enabled_settings(BREVO_WEBHOOK_USERNAME="user:with-colon", BREVO_WEBHOOK_PASSWORD=self.webhook_password):
            colon_username = self.client.post(self.webhook_url, data="{}", content_type="application/json", HTTP_AUTHORIZATION=self.auth_header(username="user:with-colon"))

        self.assertEqual(empty.status_code, 401)
        self.assertEqual(colon_username.status_code, 401)

    def test_constant_time_helper(self):
        self.assertTrue(constant_time_equals("same", "same"))
        self.assertFalse(constant_time_equals("same", "other"))
        self.assertFalse(constant_time_equals("", "other"))
        self.assertIsNone(parse_basic_auth("Bearer value"))
        self.assertIsNone(parse_basic_auth("Basic value extra"))

    def test_http_method_and_content_type_validation(self):
        with self.enabled_settings():
            get_response = self.client.get(self.webhook_url, HTTP_AUTHORIZATION=self.auth_header())
            bad_content_type = self.client.post(self.webhook_url, data="{}", content_type="text/plain", HTTP_AUTHORIZATION=self.auth_header())
            json_with_charset = self.client.post(self.webhook_url, data=json.dumps({"event": "opened"}), content_type="application/json; charset=utf-8", HTTP_AUTHORIZATION=self.auth_header())

        self.assertEqual(get_response.status_code, 405)
        self.assertEqual(bad_content_type.status_code, 415)
        self.assertEqual(json_with_charset.status_code, 200)

    def test_body_validation(self):
        with self.enabled_settings(BREVO_WEBHOOK_MAX_BODY_BYTES=16):
            empty = self.post_raw_json(b"")
            too_large = self.client.post(self.webhook_url, data=json.dumps({"event": "delivered", "padding": "x" * 100}), content_type="application/json", HTTP_AUTHORIZATION=self.auth_header())
            with patch("updates.webhooks.json.loads") as mocked_loads:
                declared_too_large = self.client.generic("POST", self.webhook_url, data=b"{}", content_type="application/json", CONTENT_LENGTH="1024", HTTP_AUTHORIZATION=self.auth_header())
        with self.enabled_settings():
            invalid_json = self.client.post(self.webhook_url, data="{not-json", content_type="application/json", HTTP_AUTHORIZATION=self.auth_header())
            array_json = self.client.post(self.webhook_url, data=json.dumps([]), content_type="application/json", HTTP_AUTHORIZATION=self.auth_header())
            missing_event = self.client.post(self.webhook_url, data=json.dumps({"reason": "safe"}), content_type="application/json", HTTP_AUTHORIZATION=self.auth_header())

        self.assertEqual(empty.status_code, 400)
        self.assertEqual(too_large.status_code, 413)
        self.assertEqual(declared_too_large.status_code, 413)
        mocked_loads.assert_not_called()
        self.assertEqual(invalid_json.status_code, 400)
        self.assertEqual(array_json.status_code, 400)
        self.assertEqual(missing_event.status_code, 400)

    def test_supported_events_are_accepted_and_processed(self):
        expected = {
            "delivered": OutgoingEmail.DeliveryStatus.DELIVERED,
            "soft_bounce": OutgoingEmail.DeliveryStatus.DELAYED,
            "deferred": OutgoingEmail.DeliveryStatus.DELAYED,
            "hard_bounce": OutgoingEmail.DeliveryStatus.HARD_BOUNCED,
            "invalid_email": OutgoingEmail.DeliveryStatus.INVALID,
            "blocked": OutgoingEmail.DeliveryStatus.BLOCKED,
            "spam": OutgoingEmail.DeliveryStatus.COMPLAINED,
            "error": OutgoingEmail.DeliveryStatus.DELAYED,
            "unsubscribed": OutgoingEmail.DeliveryStatus.PENDING,
        }
        with self.enabled_settings():
            for event_type, status in expected.items():
                email = self.make_submitted_email()
                if event_type == "unsubscribed":
                    EmailSuppression.objects.filter(recipient_email=email.recipient_email).delete()
                response = self.post_json(self.payload(email, event_type, event_id=f"{event_type}-{email.pk}"))
                email.refresh_from_db()

                self.assertEqual(response.status_code, 200)
                self.assertEqual(email.delivery_status, status)
                if event_type == "unsubscribed":
                    self.assertTrue(email.delivery_requires_review)
                    self.assertFalse(EmailSuppression.objects.filter(recipient_email=email.recipient_email, is_active=True).exists())

    def test_duplicate_event_returns_200_without_duplicate_history(self):
        email = self.make_submitted_email()
        payload = self.payload(email, "delivered")

        with self.enabled_settings():
            first = self.post_json(payload)
            second = self.post_json(payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(EmailDeliveryEvent.objects.count(), 1)

    def test_unknown_token_returns_200_and_creates_unmatched_event_only(self):
        email = self.make_submitted_email()
        payload = self.payload(email, "delivered")
        payload["X-Mailin-custom"] = json.dumps({"correlation_token": "unknown-token"})
        payload["email"] = email.recipient_email
        payload["subject"] = email.subject_snapshot
        payload["message-id"] = "provider-message-safe"

        with self.enabled_settings():
            response = self.post_json(payload)
        email.refresh_from_db()
        event = EmailDeliveryEvent.objects.get()

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(event.email)
        self.assertEqual(event.match_status, EmailDeliveryEvent.MatchStatus.UNMATCHED)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.PENDING)

    def test_alternative_payload_fields_do_not_match_messages(self):
        email = self.make_submitted_email()
        payload = {
            "event": "delivered",
            "correlation_token": email.correlation_token,
            "message-id": "provider-message-safe",
            "event_id": "top-level-token-ignored",
            "email": email.recipient_email,
            "subject": email.subject_snapshot,
            "reason": "safe reason",
        }

        with self.enabled_settings():
            response = self.post_json(payload)
        email.refresh_from_db()
        event = EmailDeliveryEvent.objects.get()

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(event.email)
        self.assertEqual(event.match_status, EmailDeliveryEvent.MatchStatus.UNMATCHED)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.PENDING)

    def test_x_mailin_custom_must_be_limited_expected_string(self):
        email = self.make_submitted_email()
        bad_values = [
            {"correlation_token": email.correlation_token},
            "not-json",
            json.dumps([]),
            json.dumps({"correlation_token": ""}),
            json.dumps({"correlation_token": "x" * 129}),
            json.dumps({"correlation_token": email.correlation_token}) + ("x" * 600),
        ]

        with self.enabled_settings():
            for index, bad_value in enumerate(bad_values):
                payload = self.payload(email, "delivered", event_id=f"bad-custom-{index}")
                payload["X-Mailin-custom"] = bad_value
                response = self.post_json(payload)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(EmailDeliveryEvent.objects.count(), 0)

    def test_old_message_without_token_is_not_matched_by_message_id(self):
        email = self.make_submitted_email()
        OutgoingEmail.objects.filter(pk=email.pk).update(correlation_token="")
        payload = {
            "event": "delivered",
            "message-id": "provider-message-safe",
            "event_id": "old-message-no-token",
            "email": email.recipient_email,
            "subject": email.subject_snapshot,
            "reason": "safe reason",
        }

        with self.enabled_settings():
            response = self.post_json(payload)
        email.refresh_from_db()
        event = EmailDeliveryEvent.objects.get()

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(event.email)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.PENDING)

    def test_marketing_and_unknown_events_return_200_without_history(self):
        email = self.make_submitted_email()
        with self.enabled_settings():
            for event_type in ["opened", "unique_opened", "click", "profile_updated"]:
                response = self.post_json(self.payload(email, event_type, event_id=f"ignored-{event_type}"))
                self.assertEqual(response.status_code, 200)

        email.refresh_from_db()
        self.assertEqual(EmailDeliveryEvent.objects.count(), 0)
        self.assertEqual(email.delivery_status, OutgoingEmail.DeliveryStatus.PENDING)

    @override_settings(SMTP_USERNAME=TEST_SMTP_USERNAME, SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER)
    def test_extra_fields_and_long_values_are_safely_ignored_or_sanitized(self):
        email = self.make_submitted_email()
        payload = self.payload(
            email,
            "hard_bounce",
            reason=f"{TEST_SMTP_USERNAME} {TEST_SMTP_PASSWORD_MARKER} client@example.com 192.0.2.20 " + ("x" * 1500),
            provider_headers={"auth_header_marker": "redacted"},
            ip="203.0.113.10",
        )

        with self.enabled_settings():
            response = self.post_json(payload)
        event = EmailDeliveryEvent.objects.get()

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(event.reason), 1000)
        self.assertNotIn(TEST_SMTP_USERNAME, event.reason)
        self.assertNotIn(TEST_SMTP_PASSWORD_MARKER, event.reason)
        self.assertNotIn("client@example.com", event.reason)
        self.assertNotIn("192.0.2.20", event.reason)
        self.assertNotIn("provider_headers", event.metadata)
        self.assertNotIn("203.0.113.10", str(event.metadata))

    def test_internal_error_returns_safe_500(self):
        email = self.make_submitted_email()
        self.client.raise_request_exception = False

        with self.enabled_settings():
            with patch("updates.webhooks.process_brevo_delivery_event", side_effect=RuntimeError("internal safe error")):
                response = self.post_json(self.payload(email, "delivered"))

        self.assertEqual(response.status_code, 500)
        self.assertNotIn(self.webhook_password.encode("utf-8"), response.content)
        self.assertNotIn(email.correlation_token.encode("utf-8"), response.content)
        self.assertLessEqual(len(response.content), 64)

    def test_local_acceptance_payloads(self):
        delivered_email = self.make_submitted_email()
        sequence_email = self.make_submitted_email()
        hard_bounce_email = self.make_submitted_email()
        unsubscribed_email = self.make_submitted_email()
        unknown_payload = self.payload(delivered_email, "delivered", event_id="unknown-local")
        unknown_payload["X-Mailin-custom"] = json.dumps({"correlation_token": "unknown-local-token"})

        with self.enabled_settings():
            delivered = self.post_json(self.payload(delivered_email, "delivered", event_id="local-delivered"))
            repeated = self.post_json(self.payload(delivered_email, "delivered", event_id="local-delivered"))
            deferred = self.post_json(self.payload(sequence_email, "deferred", event_id="local-deferred"))
            delivered_after_deferred = self.post_json(self.payload(sequence_email, "delivered", event_id="local-delivered-after-deferred"))
            hard_bounce = self.post_json(self.payload(hard_bounce_email, "hard_bounce", event_id="local-hard-bounce"))
            EmailSuppression.objects.filter(recipient_email=unsubscribed_email.recipient_email).delete()
            unsubscribed = self.post_json(self.payload(unsubscribed_email, "unsubscribed", event_id="local-unsubscribed"))
            unknown = self.post_json(unknown_payload)
            marketing = self.post_json(self.payload(delivered_email, "opened", event_id="local-opened"))
            wrong_auth = self.client.post(
                self.webhook_url,
                data=json.dumps(self.payload(delivered_email, "delivered", event_id="wrong-auth")),
                content_type="application/json",
                HTTP_AUTHORIZATION=self.auth_header(password="wrong"),
            )
        with self.enabled_settings(BREVO_WEBHOOK_MAX_BODY_BYTES=16):
            too_large = self.client.post(self.webhook_url, data=json.dumps({"event": "delivered", "padding": "x" * 100}), content_type="application/json", HTTP_AUTHORIZATION=self.auth_header())
        self.client.raise_request_exception = False
        with self.enabled_settings():
            with patch("updates.webhooks.process_brevo_delivery_event", side_effect=RuntimeError("safe")):
                internal_error = self.post_json(self.payload(delivered_email, "delivered", event_id="local-internal-error"))

        sequence_email.refresh_from_db()
        unsubscribed_email.refresh_from_db()
        self.assertEqual(
            [delivered.status_code, repeated.status_code, deferred.status_code, delivered_after_deferred.status_code, hard_bounce.status_code, unsubscribed.status_code, unknown.status_code, marketing.status_code, wrong_auth.status_code, too_large.status_code, internal_error.status_code],
            [200, 200, 200, 200, 200, 200, 200, 200, 401, 413, 500],
        )
        self.assertEqual(sequence_email.delivery_status, OutgoingEmail.DeliveryStatus.DELIVERED)
        self.assertTrue(unsubscribed_email.delivery_requires_review)
        self.assertFalse(EmailSuppression.objects.filter(recipient_email=unsubscribed_email.recipient_email, is_active=True).exists())
        self.assertEqual(EmailDeliveryEvent.objects.filter(match_status=EmailDeliveryEvent.MatchStatus.UNMATCHED).count(), 1)


class UpdatePackageTests(TestCase):
    def setUp(self):
        FakeSMTPClient.instances.clear()
        FakeSMTPClient.behavior = "success"
        email_queue.SMTP_CLIENT_FACTORY = None
        self.admin = get_user_model().objects.create_superuser(username="admin", password="password", email="admin@example.com")
        self.distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            curator_code="16",
            email="client@example.com",
        )
        self.channel = EmailChannel.objects.create(
            name="File",
            env_prefix="FILE",
            is_active=True,
            from_name="Baltikons",
            from_email="baltikon@baltikon.lv",
            reply_to_email="baltikon@baltikon.lv",
        )
        template = EmailTemplate.objects.create(
            name="Manual",
            kind=EmailTemplate.TemplateKind.MANUAL_UPDATE,
            subject="Manual update {{ package_date }}",
            html_body="<p>{{ package_title }}</p>",
            text_body="{{ package_title }}",
            created_by=self.admin,
        )
        self.template_version = template.create_version(created_by=self.admin)

    def tearDown(self):
        email_queue.SMTP_CLIENT_FACTORY = None
        super().tearDown()

    def upload_set(self, token="0706", contents=None):
        contents = contents or {
            "CONS#DD{token}#0000.ANS": b"cons",
            "RLAW398#DD{token}#0000.ANS": b"part0",
            "RLAW398#DD{token}#0001.ANS": b"part1",
            "RLAW398#DD{token}#0002.ANS": b"part2",
        }
        return [SimpleUploadedFile(name.format(token=token), content) for name, content in contents.items()]

    def make_package(self, *, token="0706", package_date=None, activate=False, contents=None):
        package, _created = create_update_package_from_uploads(
            uploaded_files=self.upload_set(token=token, contents=contents),
            package_date=package_date or package_date_from_token(token, 2026),
            actor=self.admin,
            activate=activate,
        )
        return package

    def make_email(self, package=None):
        return OutgoingEmail.objects.create(
            distribution=self.distribution,
            recipient_email="client@example.com",
            template_version=self.template_version,
            channel=self.channel,
            package=package,
            created_by=self.admin,
            subject_snapshot="Manual update",
            html_body_snapshot="<p>Hello</p>",
            text_body_snapshot="Hello",
            from_name_snapshot="Baltikons",
            from_email_snapshot="baltikon@baltikon.lv",
            reply_to_email_snapshot="baltikon@baltikon.lv",
        )

    def test_package_date_token_0706_is_july_sixth(self):
        self.assertEqual(package_date_from_token("0706", 2026), timezone.datetime(2026, 7, 6).date())

    @override_settings(UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB=25, UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB=6, EMAIL_MIME_MAX_SIZE_MB=10)
    def test_valid_package_upload_builds_zip_and_manifest(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package, created = create_update_package_from_uploads(
                uploaded_files=self.upload_set(),
                package_date=timezone.datetime(2026, 7, 6).date(),
                actor=self.admin,
                activate=True,
            )
            self.assertTrue(created)
            self.assertEqual(package.status, UpdatePackage.PackageStatus.ACTIVE)
            self.assertEqual(package.date_token, "0706")
            self.assertTrue(package.email_usable)
            self.assertEqual(package.files.count(), 4)
            self.assertTrue(Path(package.zip_storage_path).exists())
            self.assertEqual(sha256_file(Path(package.zip_storage_path)), package.zip_sha256)
            with zipfile.ZipFile(package.zip_storage_path, "r") as archive:
                self.assertEqual(set(archive.namelist()), {file.canonical_filename for file in package.files.all()})

    def test_package_upload_accepts_lowercase_extension_and_rejects_missing_extra_or_bad_name(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            files = self.upload_set()
            files[0] = SimpleUploadedFile("CONS#DD0706#0000.ans", b"cons")
            package, _created = create_update_package_from_uploads(uploaded_files=files, package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            self.assertEqual(package.files.count(), 4)
            with self.assertRaises(PackageValidationError):
                create_update_package_from_uploads(uploaded_files=files[:3], package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            with self.assertRaises(PackageValidationError):
                create_update_package_from_uploads(uploaded_files=files + [SimpleUploadedFile("extra.ANS", b"x")], package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            bad = self.upload_set()
            bad[0] = SimpleUploadedFile("CONS#0706#0000.ANS", b"cons")
            with self.assertRaises(PackageValidationError):
                create_update_package_from_uploads(uploaded_files=bad, package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)

    def test_package_upload_rejects_duplicate_names_different_tokens_empty_and_future(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            duplicated = [
                SimpleUploadedFile("CONS#DD0706#0000.ANS", b"1"),
                SimpleUploadedFile("CONS#DD0706#0000.ans", b"2"),
                SimpleUploadedFile("RLAW398#DD0706#0001.ANS", b"3"),
                SimpleUploadedFile("RLAW398#DD0706#0002.ANS", b"4"),
            ]
            with self.assertRaises(PackageValidationError):
                create_update_package_from_uploads(uploaded_files=duplicated, package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            mixed = self.upload_set()
            mixed[1] = SimpleUploadedFile("RLAW398#DD0707#0000.ANS", b"part0")
            with self.assertRaises(PackageValidationError):
                create_update_package_from_uploads(uploaded_files=mixed, package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            empty = self.upload_set()
            empty[0] = SimpleUploadedFile("CONS#DD0706#0000.ANS", b"")
            with self.assertRaises(PackageValidationError):
                create_update_package_from_uploads(uploaded_files=empty, package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            with self.assertRaises(PackageValidationError):
                create_update_package_from_uploads(uploaded_files=self.upload_set(), package_date=timezone.localdate() + timedelta(days=1), actor=self.admin)

    def test_february_29_validation_respects_year(self):
        self.assertEqual(package_date_from_token("0229", 2024), timezone.datetime(2024, 2, 29).date())
        with self.assertRaises(PackageValidationError):
            package_date_from_token("0229", 2025)

    def test_package_age_boundaries_82_83_89_90_days(self):
        package = UpdatePackage.objects.create(
            title="Boundary",
            valid_from=timezone.datetime(2026, 1, 1).date(),
            validation_status=UpdatePackage.ValidationStatus.VALID,
            email_usable=True,
            created_by=self.admin,
        )
        self.assertEqual(package.sendability(timezone.datetime(2026, 3, 24).date()), "normal")
        self.assertEqual(package.sendability(timezone.datetime(2026, 3, 25).date()), "admin_confirmation_required")
        self.assertEqual(package.sendability(timezone.datetime(2026, 3, 31).date()), "admin_confirmation_required")
        self.assertEqual(package.sendability(timezone.datetime(2026, 4, 1).date()), "blocked")

    def test_december_package_uploaded_in_january_uses_selected_year(self):
        self.assertEqual(package_date_from_token("1231", 2025), timezone.datetime(2025, 12, 31).date())
        self.assertEqual(package_date_from_token("0102", 2026), timezone.datetime(2026, 1, 2).date())

    def test_duplicate_package_is_detected_by_canonical_fingerprint(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            first, created = create_update_package_from_uploads(uploaded_files=self.upload_set(), package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            second, created_again = create_update_package_from_uploads(uploaded_files=list(reversed(self.upload_set())), package_date=timezone.datetime(2026, 7, 6).date(), actor=self.admin)
            self.assertTrue(created)
            self.assertFalse(created_again)
            self.assertEqual(first.pk, second.pk)
            self.assertEqual(UpdatePackage.objects.count(), 1)

    def test_same_date_different_content_is_new_version(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            first = self.make_package()
            second = self.make_package(contents={
                "CONS#DD{token}#0000.ANS": b"cons-new",
                "RLAW398#DD{token}#0000.ANS": b"part0",
                "RLAW398#DD{token}#0001.ANS": b"part1",
                "RLAW398#DD{token}#0002.ANS": b"part2",
            })
            self.assertNotEqual(first.pk, second.pk)
            self.assertEqual(UpdatePackage.objects.count(), 2)

    def test_only_one_active_package_and_failed_activation_keeps_previous_active(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            first = self.make_package(activate=True)
            second = self.make_package(token="0707", package_date=timezone.datetime(2026, 7, 7).date())
            activate_package(second, actor=self.admin)
            first.refresh_from_db()
            second.refresh_from_db()
            self.assertEqual(first.status, UpdatePackage.PackageStatus.STALE)
            self.assertEqual(second.status, UpdatePackage.PackageStatus.ACTIVE)
            with override_settings(UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB=0):
                too_large = self.make_package(token="0708", package_date=timezone.datetime(2026, 7, 8).date())
            with self.assertRaises(PackageValidationError):
                activate_package(too_large, actor=self.admin)
            second.refresh_from_db()
            self.assertEqual(second.status, UpdatePackage.PackageStatus.ACTIVE)

    @override_settings(UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB=0)
    def test_valid_package_can_be_too_large_for_email(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package()
            self.assertFalse(package.email_usable)
            self.assertEqual(package.validation_status, UpdatePackage.ValidationStatus.VALID_TOO_LARGE_FOR_EMAIL)

    @override_settings(UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB=1, UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB=6)
    def test_source_size_exact_limit_passes_and_over_limit_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            contents = {
                "CONS#DD{token}#0000.ANS": b"a" * (mb_to_bytes(1) - 3),
                "RLAW398#DD{token}#0000.ANS": b"b",
                "RLAW398#DD{token}#0001.ANS": b"c",
                "RLAW398#DD{token}#0002.ANS": b"d",
            }
            package = self.make_package(contents=contents)
            self.assertEqual(package.source_total_size, mb_to_bytes(1))

            over = dict(contents)
            over["RLAW398#DD{token}#0002.ANS"] = b"dd"
            with self.assertRaises(PackageValidationError):
                self.make_package(token="0707", package_date=timezone.datetime(2026, 7, 7).date(), contents=over)

    def test_package_size_limits_are_inclusive(self):
        self.assertTrue(is_within_mb_limit(mb_to_bytes(25), 25))
        self.assertFalse(is_within_mb_limit(mb_to_bytes(25) + 1, 25))
        self.assertTrue(is_within_mb_limit(mb_to_bytes(6), 6))
        self.assertFalse(is_within_mb_limit(mb_to_bytes(6) + 1, 6))
        self.assertTrue(is_within_mb_limit(mb_to_bytes(10), 10))
        self.assertFalse(is_within_mb_limit(mb_to_bytes(10) + 1, 10))

    def test_regular_staff_does_not_get_package_management_permission_implicitly(self):
        staff = get_user_model().objects.create_user(username="staff2", password="password", is_staff=True)
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            with self.assertRaises(PermissionDenied):
                create_update_package_from_uploads(uploaded_files=self.upload_set(), package_date=timezone.datetime(2026, 7, 6).date(), actor=staff)

    def test_user_without_prepare_email_cannot_download_package_zip(self):
        user = get_user_model().objects.create_user(username="package-viewer", password="password")
        self.client.force_login(user)
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package(activate=True)
            response = self.client.get(reverse("update_package_download_zip", args=[package.pk]))
            self.assertEqual(response.status_code, 403)

    def test_curator_with_prepare_email_can_download_package_zip(self):
        curator = get_user_model().objects.create_user(username="curator-package", password="password")
        curator.user_permissions.add(Permission.objects.get(codename="prepare_email"))
        self.client.force_login(curator)
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package(activate=True)

            detail = self.client.get(reverse("update_package_detail", args=[package.pk]))
            response = self.client.get(reverse("update_package_download_zip", args=[package.pk]))

            self.assertContains(detail, "Скачать ZIP")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/zip")

    def test_package_detail_ui_hides_active_button_and_override_until_required(self):
        self.client.force_login(self.admin)
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            active = self.make_package(activate=True)
            response = self.client.get(reverse("update_package_detail", args=[active.pk]))
            self.assertContains(response, "Текущий активный комплект")
            self.assertNotContains(response, "Сделать активным")

            normal = self.make_package(token="0707", package_date=timezone.datetime(2026, 7, 7).date())
            response = self.client.get(reverse("update_package_detail", args=[normal.pk]))
            self.assertContains(response, "Сделать активным")
            self.assertNotContains(response, "Причина административного подтверждения")

            borderline_date = timezone.localdate() - timedelta(days=84)
            borderline = self.make_package(token=borderline_date.strftime("%m%d"), package_date=borderline_date)
            response = self.client.get(reverse("update_package_detail", args=[borderline.pk]))
            self.assertContains(response, "Сделать активным")
            self.assertContains(response, "Причина административного подтверждения")

            expired_date = timezone.localdate() - timedelta(days=91)
            expired = self.make_package(token=expired_date.strftime("%m%d"), package_date=expired_date)
            response = self.client.get(reverse("update_package_detail", args=[expired.pk]))
            self.assertContains(response, "Активация недоступна")
            self.assertNotContains(response, "Сделать активным")

    @override_settings(UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB=25, UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB=6, EMAIL_MIME_MAX_SIZE_MB=10)
    def test_attachment_snapshot_is_immutable_and_mime_contains_zip(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package(activate=True)
            email = self.make_email(package=package)
            email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin)
            attachment = create_attachment_snapshot(email, actor=self.admin)
            email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin)
            attachment.filename = "changed.zip"
            with self.assertRaises(ValidationError):
                attachment.save()
            email = OutgoingEmail.objects.get(pk=email.pk)
            mime_bytes = build_mime_message(email)
            message = BytesParser(policy=policy.default).parsebytes(mime_bytes)
            attachments = list(message.iter_attachments())
            self.assertEqual(len(attachments), 1)
            self.assertEqual(attachments[0].get_content_type(), "application/zip")
            self.assertEqual(attachments[0].get_filename(), package.zip_filename)
            self.assertEqual(hashlib.sha256(attachments[0].get_payload(decode=True)).hexdigest(), package.zip_sha256)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_revoked_or_expired_package_is_blocked_before_queue(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package(activate=True)
            email = self.make_email(package=package)
            email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin)
            create_attachment_snapshot(email, actor=self.admin)
            email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin)
            revoke_package(package, actor=self.admin, reason="test revoke")
            with self.assertRaises(MailQueueError):
                queue_confirmed_emails([email.pk], actor=self.admin)

            package.status = UpdatePackage.PackageStatus.ACTIVE
            package.revoke_reason = ""
            package.save()
            package.status = UpdatePackage.PackageStatus.EXPIRED
            package.save()
            with self.assertRaises(MailQueueError):
                queue_confirmed_emails([email.pk], actor=self.admin)

            package.status = UpdatePackage.PackageStatus.ACTIVE
            package.valid_from = timezone.localdate() - timedelta(days=90)
            package.save()
            with self.assertRaises(MailQueueError):
                queue_confirmed_emails([email.pk], actor=self.admin)

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
    def test_changed_zip_sha256_is_blocked_before_queue(self):
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package(activate=True)
            email = self.make_email(package=package)
            email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin)
            create_attachment_snapshot(email, actor=self.admin)
            email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin)
            Path(package.zip_storage_path).write_bytes(b"changed")
            with self.assertRaises(MailQueueError):
                queue_confirmed_emails([email.pk], actor=self.admin)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USERNAME=TEST_SMTP_USERNAME,
        SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["client@example.com"],
    )
    def test_smtp_package_attachment_snapshot_is_sent_by_fake_backend(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package(activate=True)
            email = self.make_email(package=package)
            email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin)
            create_attachment_snapshot(email, actor=self.admin)
            email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin)
            queue_confirmed_emails([email.pk], actor=self.admin)

            processed = process_mail_queue_once(worker_id="smtp-package-worker", limit=1)

            email.refresh_from_db()
            self.assertEqual(processed, 1)
            self.assertEqual(email.status, OutgoingEmail.Status.SUBMITTED)
            sent = FakeSMTPClient.instances[0].sent_messages[0]
            attachments = list(sent.iter_attachments())
            self.assertEqual(len(attachments), 1)
            self.assertEqual(hashlib.sha256(attachments[0].get_payload(decode=True)).hexdigest(), package.zip_sha256)

    @override_settings(
        EMAIL_SENDING_ENABLED=True,
        EMAIL_BACKEND_MODE="smtp",
        MAIL_EMERGENCY_STOP=False,
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USERNAME=TEST_SMTP_USERNAME,
        SMTP_PASSWORD=TEST_SMTP_PASSWORD_MARKER,
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        SMTP_TIMEOUT=5,
        EMAIL_SMTP_RECIPIENT_ALLOWLIST=["client@example.com"],
    )
    def test_smtp_rechecks_package_status_and_zip_sha_before_connection(self):
        email_queue.SMTP_CLIENT_FACTORY = FakeSMTPClient
        with tempfile.TemporaryDirectory() as temp_dir, override_settings(UPDATE_PACKAGE_STORAGE_DIR=temp_dir):
            package = self.make_package(activate=True)
            email = self.make_email(package=package)
            email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin)
            create_attachment_snapshot(email, actor=self.admin)
            email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin)
            queue_confirmed_emails([email.pk], actor=self.admin)
            claim_next_queued_email(worker_id="smtp-package-worker")
            UpdatePackage.objects.filter(pk=package.pk).update(status=UpdatePackage.PackageStatus.REVOKED)

            attempt = process_email(email, worker_id="smtp-package-worker")

            email.refresh_from_db()
            self.assertEqual(email.status, OutgoingEmail.Status.PERMANENT_FAILED)
            self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
            self.assertTrue(email.last_error)
            self.assertEqual(len(FakeSMTPClient.instances), 0)
            checksum_package = self.make_package(token="0707", package_date=timezone.datetime(2026, 7, 7).date(), activate=True)
            checksum_email = self.make_email(package=checksum_package)
            checksum_email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin)
            create_attachment_snapshot(checksum_email, actor=self.admin)
            checksum_email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin)
            queue_confirmed_emails([checksum_email.pk], actor=self.admin)
            claim_next_queued_email(worker_id="smtp-package-worker")
            Path(checksum_package.zip_storage_path).write_bytes(b"changed after confirmation")

            attempt = process_email(checksum_email, worker_id="smtp-package-worker")

            checksum_email.refresh_from_db()
            self.assertEqual(checksum_email.status, OutgoingEmail.Status.PERMANENT_FAILED)
            self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
            self.assertIn("ZIP", checksum_email.last_error)
            self.assertEqual(len(FakeSMTPClient.instances), 0)

            old_package = self.make_package(token="0708", package_date=timezone.datetime(2026, 7, 8).date(), activate=True)
            old_email = self.make_email(package=old_package)
            old_email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.admin)
            create_attachment_snapshot(old_email, actor=self.admin)
            old_email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.admin)
            queue_confirmed_emails([old_email.pk], actor=self.admin)
            claim_next_queued_email(worker_id="smtp-package-worker")
            UpdatePackage.objects.filter(pk=old_package.pk).update(valid_from=timezone.localdate() - timedelta(days=90))

            attempt = process_email(old_email, worker_id="smtp-package-worker")

            old_email.refresh_from_db()
            self.assertEqual(old_email.status, OutgoingEmail.Status.PERMANENT_FAILED)
            self.assertEqual(attempt.result, EmailSendAttempt.AttemptResult.PERMANENT_FAILED)
            self.assertTrue(old_email.last_error)
            self.assertEqual(len(FakeSMTPClient.instances), 0)
