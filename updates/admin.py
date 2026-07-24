from django.contrib import admin

from .models import (
    BankSnapshot,
    ClientDistribution,
    ClientChangeLog,
    ClientPresenceHistory,
    CuratorAccount,
    DistributionStatusSnapshot,
    EmailChannel,
    EmailDeliveryEvent,
    EmailPreparationBatch,
    EmailSendAttempt,
    EmailSuppression,
    EmailTemplate,
    EmailTemplateVersion,
    ImportBatch,
    ImportIssue,
    OutgoingEmail,
    OutgoingEmailAttachment,
    OutgoingEmailRecipient,
    StatusSnapshot,
    StatusThreshold,
    UpdateEvent,
    UpdateDigest,
    UpdateDigestVersion,
    UpdatePackage,
    UpdatePackageFile,
    UserActionLog,
    XmlImport,
)


@admin.register(ClientDistribution)
class ClientDistributionAdmin(admin.ModelAdmin):
    list_display = ("distr_no", "client_title", "curator_name", "payed_till", "state", "disappeared_at")
    list_filter = ("state", "curator_code", "curator_name")
    search_fields = ("distr_no", "client_title", "phone", "email", "contact_name")


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    list_display = ("import_type", "status", "source_name", "started_at", "finished_at", "success_items", "warning_items", "error_items")
    list_filter = ("import_type", "status")
    search_fields = ("source_name",)


@admin.register(ImportIssue)
class ImportIssueAdmin(admin.ModelAdmin):
    list_display = ("level", "source", "source_ref", "issue_type", "created_at")
    list_filter = ("level", "source", "issue_type")
    search_fields = ("source_ref", "description")


@admin.register(XmlImport)
class XmlImportAdmin(admin.ModelAdmin):
    list_display = ("source_filename", "file_distr_no", "xml_distr_no", "match_status", "imported_at")
    list_filter = ("match_status",)
    search_fields = ("source_filename", "file_distr_no", "xml_distr_no")


@admin.register(BankSnapshot)
class BankSnapshotAdmin(admin.ModelAdmin):
    list_display = ("distr_no", "directory", "n_cat", "compliance", "integrity_status", "created_at")
    list_filter = ("integrity_status", "compliance")
    search_fields = ("distr_no", "directory", "name")


@admin.register(UpdateEvent)
class UpdateEventAdmin(admin.ModelAdmin):
    list_display = ("distr_no", "event_date", "event_time", "kind", "docs", "complect")
    list_filter = ("kind",)
    search_fields = ("distr_no", "complect")


@admin.register(EmailChannel)
class EmailChannelAdmin(admin.ModelAdmin):
    list_display = ("name", "channel_type", "env_prefix", "is_active", "from_email", "reply_to_email")
    list_filter = ("channel_type", "is_active")
    search_fields = ("name", "env_prefix", "from_email", "reply_to_email")


@admin.register(EmailTemplate)
class EmailTemplateAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "is_active", "staff_only", "updated_at")
    list_filter = ("kind", "is_active", "staff_only")
    search_fields = ("name", "subject")


@admin.register(EmailTemplateVersion)
class EmailTemplateVersionAdmin(admin.ModelAdmin):
    list_display = ("template", "version_number", "subject", "created_at")
    list_filter = ("template__kind",)
    search_fields = ("template__name", "subject")


@admin.register(UpdateDigest)
class UpdateDigestAdmin(admin.ModelAdmin):
    list_display = ("title", "update_period", "status", "updated_at")
    list_filter = ("status",)
    search_fields = ("title", "update_period")


@admin.register(UpdateDigestVersion)
class UpdateDigestVersionAdmin(admin.ModelAdmin):
    list_display = ("digest", "version_number", "title", "created_at")
    search_fields = ("digest__title", "title", "update_period")


@admin.register(UpdatePackage)
class UpdatePackageAdmin(admin.ModelAdmin):
    list_display = ("title", "version_number", "valid_from", "status", "validation_status", "email_usable", "zip_filename", "zip_size")
    list_filter = ("status", "validation_status", "email_usable", "valid_from")
    search_fields = ("title", "zip_filename", "zip_sha256", "package_fingerprint")
    readonly_fields = ("package_fingerprint", "zip_sha256", "zip_storage_path", "zip_created_at", "source_total_size")


@admin.register(UpdatePackageFile)
class UpdatePackageFileAdmin(admin.ModelAdmin):
    list_display = ("package", "file_index", "canonical_filename", "original_filename", "size", "mime_type")
    search_fields = ("package__title", "canonical_filename", "original_filename", "sha256")


class OutgoingEmailRecipientInline(admin.StackedInline):
    model = OutgoingEmailRecipient
    extra = 0
    max_num = 1


class OutgoingEmailAttachmentInline(admin.StackedInline):
    model = OutgoingEmailAttachment
    extra = 0
    max_num = 1


@admin.register(OutgoingEmail)
class OutgoingEmailAdmin(admin.ModelAdmin):
    list_display = ("recipient_email", "distribution", "status", "delivery_status", "created_by", "created_at", "queued_at", "submitted_at", "delivery_updated_at")
    list_filter = ("status", "delivery_status", "delivery_requires_review", "channel")
    search_fields = ("recipient_email", "distribution__distr_no", "distribution__client_title", "subject_snapshot")
    readonly_fields = ("idempotency_key", "correlation_token", "confirmed_fingerprint", "previewed_at", "confirmed_at", "queued_at", "submitted_at", "delivery_updated_at")
    inlines = [OutgoingEmailRecipientInline, OutgoingEmailAttachmentInline]


@admin.register(EmailPreparationBatch)
class EmailPreparationBatchAdmin(admin.ModelAdmin):
    list_display = ("id", "created_by", "created_at", "note")
    search_fields = ("note", "created_by__username")


@admin.register(EmailSendAttempt)
class EmailSendAttemptAdmin(admin.ModelAdmin):
    list_display = ("email", "attempt_number", "backend", "result", "smtp_response_code", "status_before", "status_after", "started_at", "finished_at")
    list_filter = ("backend", "result", "can_retry")
    search_fields = ("email__recipient_email", "smtp_message_id", "smtp_response", "sanitized_error", "mime_sha256", "artifact_path")
    readonly_fields = ("mime_sha256", "artifact_path", "smtp_response_code", "smtp_response", "started_at", "finished_at")


@admin.register(EmailDeliveryEvent)
class EmailDeliveryEventAdmin(admin.ModelAdmin):
    list_display = ("email", "event_type", "delivery_status", "match_status", "requires_review", "provider_event_id", "occurred_at", "received_at")
    list_filter = ("event_type", "delivery_status", "match_status", "requires_review")
    search_fields = ("email__recipient_email", "provider_event_id", "provider_message_id", "event_fingerprint", "reason")
    readonly_fields = ("event_fingerprint", "correlation_token_hash", "received_at")


@admin.register(EmailSuppression)
class EmailSuppressionAdmin(admin.ModelAdmin):
    list_display = ("recipient_email", "reason", "is_active", "created_at", "lifted_at")
    list_filter = ("reason", "is_active")
    search_fields = ("recipient_email", "details", "lift_reason")
    readonly_fields = ("source_event", "created_at", "updated_at")


admin.site.register(ClientPresenceHistory)
admin.site.register(ClientChangeLog)
admin.site.register(UserActionLog)
admin.site.register(CuratorAccount)
admin.site.register(DistributionStatusSnapshot)
admin.site.register(StatusSnapshot)
admin.site.register(StatusThreshold)
