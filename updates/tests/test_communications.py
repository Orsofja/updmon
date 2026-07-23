import tempfile
from pathlib import Path
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from updates.email_preparation import parse_email_addresses, render_template_text, sanitize_html
from updates.email_queue import LOCMEM_OUTBOX, MailQueueError, claim_next_queued_email, process_mail_queue_once, queue_confirmed_emails, retry_email
from updates.email_workflow import validate_email_status_transition
from updates.models import (
    ClientDistribution,
    CuratorAccount,
    EmailChannel,
    EmailPreparationBatch,
    EmailSendAttempt,
    EmailTemplate,
    OutgoingEmail,
    OutgoingEmailRecipient,
    UpdateDigest,
    UpdatePackage,
    UpdatePackageFile,
)
from updates.views import scoped_current_distributions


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

    def test_curator_cannot_prepare_foreign_client_by_post(self):
        self.client.login(username="inna", password="password")
        response = self.client.post(reverse("communication_prepare"), {"distribution_ids": [self.other.pk]})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(OutgoingEmail.objects.count(), 0)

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

        from updates.email_preparation import snapshot_fingerprint

        response = self.client.post(reverse("communication_confirm_batch", args=[batch.pk]), {f"fingerprint_{email.pk}": snapshot_fingerprint(email)})
        self.assertEqual(response.status_code, 302)
        email.refresh_from_db()
        self.assertEqual(email.status, OutgoingEmail.Status.CONFIRMED)
        self.assertIsNotNone(email.confirmed_at)
        self.assertIsNone(email.queued_at)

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

    def make_draft(self, *, batch):
        from updates.email_preparation import create_email_draft

        return create_email_draft(
            distribution=self.own,
            recipient_email="client@example.com",
            template_version=self.template_version,
            digest_version=self.digest_version,
            channel=self.channel,
            created_by=self.curator_user,
            preparation_batch=batch,
        )


class CommunicationQueueTests(CommunicationPreparationTests):
    def setUp(self):
        super().setUp()
        LOCMEM_OUTBOX.clear()

    def make_confirmed(self):
        batch = EmailPreparationBatch.objects.create(created_by=self.curator_user)
        email = self.make_draft(batch=batch)
        email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=self.curator_user)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=self.curator_user)
        return email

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

    @override_settings(EMAIL_SENDING_ENABLED=True, EMAIL_BACKEND_MODE="locmem", MAIL_EMERGENCY_STOP=False)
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
        self.assertNotIn("javascript:", mime)

        processed_again = process_mail_queue_once(worker_id="test-worker", limit=1)
        self.assertEqual(processed_again, 0)
        self.assertEqual(email.send_attempts.count(), 1)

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
