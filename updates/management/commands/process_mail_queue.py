from __future__ import annotations

import signal
import socket
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from updates.email_queue import MailQueueError, process_mail_queue_once, validate_safe_mail_configuration
from updates.mail_control import get_mail_sending_state


class Command(BaseCommand):
    help = "Process the configured email queue backend."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process currently available queue and exit.")
        parser.add_argument("--limit", type=int, default=None, help="Maximum messages to process in this run.")
        parser.add_argument("--worker-id", default="", help="Safe worker identifier for audit records.")
        parser.add_argument("--max-idle-cycles", type=int, default=None, help="Internal/test helper: stop after this many idle polling cycles.")

    def handle(self, *args, **options):
        worker_id = options["worker_id"] or f"{socket.gethostname()}:{id(self)}"
        stop_requested = False

        def stop_handler(signum, frame):
            nonlocal stop_requested
            stop_requested = True

        signal.signal(signal.SIGTERM, stop_handler)
        signal.signal(signal.SIGINT, stop_handler)

        if options["once"]:
            try:
                validate_safe_mail_configuration(require_enabled=True)
            except MailQueueError as exc:
                raise CommandError(str(exc)) from exc
            processed = process_mail_queue_once(worker_id=worker_id, limit=options["limit"])
            self.stdout.write(f"Processed {processed} queued email(s).")
            return

        self.stdout.write("Mail worker started.")
        idle_cycles = 0
        while not stop_requested:
            mail_state = get_mail_sending_state()
            if mail_state.emergency_stop or not mail_state.sending_enabled:
                idle_cycles += 1
                if options["max_idle_cycles"] is not None and idle_cycles >= options["max_idle_cycles"]:
                    break
                time.sleep(getattr(settings, "MAIL_WORKER_POLL_SECONDS", 10))
                continue
            try:
                validate_safe_mail_configuration(require_enabled=True)
                processed = process_mail_queue_once(worker_id=worker_id, limit=options["limit"])
            except MailQueueError as exc:
                self.stderr.write(f"Mail worker paused: {exc}")
                idle_cycles += 1
                if options["max_idle_cycles"] is not None and idle_cycles >= options["max_idle_cycles"]:
                    break
                time.sleep(getattr(settings, "MAIL_WORKER_POLL_SECONDS", 10))
                continue
            idle_cycles = 0
            if options["limit"] and processed >= options["limit"]:
                break
            time.sleep(getattr(settings, "MAIL_WORKER_POLL_SECONDS", 10))
        self.stdout.write("Mail worker stopped.")
