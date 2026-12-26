"""
Online lesson reminders (scheduling/reminders.py). Only needed when NOTIFICATION_WORKER_MODE=external, or as a
safety net: it can run beside the in-process loop without sending anything twice.

    python manage.py process_class_reminders                 # one pass (cron, every minute)
    python manage.py process_class_reminders --loop          # long-running
"""
import argparse
import time

from django.core.management.base import BaseCommand

from scheduling.reminders import run_tick


class Command(BaseCommand):
    help = "Sends the one-hour-before reminders for online lessons."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running.")
        parser.add_argument("--interval", type=float, default=60.0, help="Seconds between passes in --loop mode.")
        parser.add_argument("--max-iterations", type=int, default=0, help=argparse.SUPPRESS)

    def handle(self, *args, **options):
        iteration = 0
        while True:
            r = run_tick()
            self.stdout.write(self.style.SUCCESS(
                f"Sessions created {r['sessions']}; reminders: {r['students']} student(s), "
                f"{r['guardians']} guardian(s), {r['guardian_pushes']} guardian push(es)."))
            iteration += 1
            if not options["loop"] or (options["max_iterations"] and iteration >= options["max_iterations"]):
                break
            time.sleep(options["interval"])
