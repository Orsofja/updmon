from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from updates.models import ClientDistribution, DistributionStatusSnapshot, StatusSnapshot, StatusThreshold
from updates.regularity import calculate_regularity
from updates.status_engine import get_update_status


class Command(BaseCommand):
    help = "Capture daily aggregate and per-distribution update status snapshots."

    def handle(self, *args, **options):
        today = timezone.localdate()
        thresholds = StatusThreshold.current()
        distributions = list(ClientDistribution.objects.exclude(state=ClientDistribution.RecordState.ARCHIVED))
        per_curator = {"": Counter()}

        with transaction.atomic():
            for distribution in distributions:
                status = get_update_status(distribution, today=today, thresholds=thresholds)
                regularity = calculate_regularity(distribution, today=today, thresholds=thresholds)
                curator_code = distribution.curator_code or ""
                per_curator.setdefault(curator_code, Counter())
                per_curator[""][status.color] += 1
                per_curator[""]["total"] += 1
                per_curator[curator_code][status.color] += 1
                per_curator[curator_code]["total"] += 1
                DistributionStatusSnapshot.objects.update_or_create(
                    snapshot_date=today,
                    distribution=distribution,
                    defaults={
                        "distr_no": distribution.distr_no,
                        "curator_code": curator_code,
                        "color": status.color,
                        "regularity": regularity.classification,
                        "days_without_update": status.days_without_update,
                    },
                )

            for curator_code, counts in per_curator.items():
                StatusSnapshot.objects.update_or_create(
                    snapshot_date=today,
                    curator_code=curator_code,
                    defaults={
                        "total": counts["total"],
                        "green": counts["green"],
                        "yellow": counts["yellow"],
                        "orange": counts["orange"],
                        "red": counts["red"],
                        "gray": counts["gray"],
                    },
                )

        self.stdout.write(self.style.SUCCESS(f"Captured status snapshots for {today}: {len(distributions)} distributions."))
