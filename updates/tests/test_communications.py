from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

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
