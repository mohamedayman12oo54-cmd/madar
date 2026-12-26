from django.core.management.base import BaseCommand

from content import availability
from content.models import ContentItem


class Command(BaseCommand):
    help = "Reconcile video availability history. Run once with --backfill right after migrating."

    def add_arguments(self, parser):
        parser.add_argument("--backfill", action="store_true",
                            help="Create ESTIMATED windows for videos that are already available.")

    def handle(self, *args, **options):
        if options["backfill"]:
            self.stdout.write(f"Estimated windows created: {availability.backfill()}")
        for pk in ContentItem.objects.filter(kind=ContentItem.Kind.VIDEO).values_list("pk", flat=True):
            availability.sync_item(pk)
        self.stdout.write("Availability is in sync.")
