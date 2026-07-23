from __future__ import annotations

import signal
import socket
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from updates.email_queue import MailQueueError, process_mail_queue_once, validate_safe_mail_configuration


class Command(BaseCommand):
    help = "Process the safe test/file email queue. Block C does not connect to SMTP."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process currently available queue and exit.")
        parser.add_argument("--limit", type=int, default=None, help="Maximum messages to process in this run.")
        parser.add_argument("--worker-id", default="", help="Safe worker identifier for audit records.")

    def handle(self, *args, **options):
        worker_id = options["worker_id"] or f"{socket.gethostname()}:{id(self)}"
        try:
            validate_safe_mail_configuration(require_enabled=True)
        except MailQueueError as exc:
            raise CommandError(str(exc))

        stop_requested = False

        def stop_handler(signum, frame):
            nonlocal stop_requested
            stop_requested = True

        signal.signal(signal.SIGTERM, stop_handler)
        signal.signal(signal.SIGINT, stop_handler)

        if options["once"]:
            processed = process_mail_queue_once(worker_id=worker_id, limit=options["limit"])
            self.stdout.write(f"Processed {processed} queued test email(s).")
            return

        self.stdout.write("Mail worker started in safe test backend mode.")
        while not stop_requested:
            if getattr(settings, "MAIL_EMERGENCY_STOP", False) or not getattr(settings, "EMAIL_SENDING_ENABLED", False):
                time.sleep(getattr(settings, "MAIL_WORKER_POLL_SECONDS", 10))
                continue
            processed = process_mail_queue_once(worker_id=worker_id, limit=options["limit"])
            if options["limit"] and processed >= options["limit"]:
                break
            time.sleep(getattr(settings, "MAIL_WORKER_POLL_SECONDS", 10))
        self.stdout.write("Mail worker stopped.")
