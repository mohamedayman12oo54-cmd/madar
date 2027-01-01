"""
Monitoring Agent evaluation (Stage 05-A). Synthetic data only; no database rows are read or written; no intervention is
executed and no quiz is generated. See ai/AGENT_EVALUATION.md.

    python manage.py evaluate_monitoring_agent --check-config
        -> validate the AGENT_LLM_* configuration. Sends nothing.

    python manage.py evaluate_monitoring_agent                       # = --mode mock --dataset development --stages pipeline
    python manage.py evaluate_monitoring_agent --mode mock --dataset all --stages 01,02,03,pipeline
        -> MOCKED run with the deterministic reference provider. Sends nothing. Writes reports.

    python manage.py evaluate_monitoring_agent --mode live --dataset development --max-requests 15 --dry-run
        -> builds every prompt and checks the worst case against the budget. Sends nothing.

    python manage.py evaluate_monitoring_agent --mode live --dataset development --max-requests 15
        -> LIVE run against the agent's own provider. Requires AGENT_LLM_EVALUATION_ENABLED=true and agent credentials.
           Never needs AGENT_FEATURE_ENABLED and never touches production routes.

    python manage.py evaluate_monitoring_agent --merge-review <report.json> <review_sheet.json>
        -> merge completed human scores; writes report.reviewed.json / .md next to the report.
"""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ai import agent_eval as ev
from ai.agent_eval_dataset import DATASET_VERSION
from ai.agent_llm import AgentLLMConfig, get_agent_llm_client
from ai.llm import LLMError

DEFAULT_OUTPUT = Path(settings.BASE_DIR) / "var" / "agent-evaluation"


def _stages(value):
    out = []
    for part in (value or "pipeline").split(","):
        key = ev.STAGE_ALIASES.get(part.strip().lower())
        if key is None:
            raise CommandError(f"Unknown stage {part!r}. Use 01, 02, 03, pipeline or all.")
        out.extend(ev.STAGES if key == "all" else [key])
    return tuple(dict.fromkeys(out))


class Command(BaseCommand):
    help = "Evaluate the Monitoring Agent on synthetic cases (mock by default; live only with explicit opt-in and budget)."

    def add_arguments(self, parser):
        parser.add_argument("--mode", choices=("mock", "live"), default="mock")
        parser.add_argument("--dataset", choices=("development", "heldout", "all"), default="development")
        parser.add_argument("--case", action="append", default=[], help="Case id (repeatable). Default: the whole split.")
        parser.add_argument("--stages", default="pipeline", help="Comma list of 01, 02, 03, pipeline, all.")
        parser.add_argument("--repeat", type=int, default=1, help=f"Runs per case for consistency (1-{ev.MAX_REPEAT}).")
        parser.add_argument("--model", default="", help="Override AGENT_LLM_MODEL for a live run (operator-trusted CLI).")
        parser.add_argument("--max-requests", type=int, default=None, help="Hard HTTP request budget (REQUIRED for live).")
        parser.add_argument("--max-tokens", type=int, default=None, help="Conservative token budget (upper-bound reservations).")
        parser.add_argument("--max-cost", default=None, help="Monetary budget (needs price metadata).")
        parser.add_argument("--pricing-file", default="", help="Optional JSON price table (see ai/agent_eval_pricing.example.json).")
        parser.add_argument("--no-probes", action="store_true", help="Mock mode: skip the adversarial probes.")
        parser.add_argument("--dry-run", action="store_true", help="Validate and build prompts only. Sends nothing.")
        parser.add_argument("--check-config", action="store_true", help="Validate AGENT_LLM_* settings only. Sends nothing.")
        parser.add_argument("--min-interval-seconds", type=float, default=0,
                            help="Live: minimum seconds between provider calls (e.g. 65 for an 8k TPM free tier).")
        parser.add_argument("--label", default="", help="Run label in the run id, e.g. smoke, baseline, heldout.")
        parser.add_argument("--output-dir", default="", help=f"Report directory (default: {DEFAULT_OUTPUT}).")
        parser.add_argument("--merge-review", nargs=2, metavar=("REPORT_JSON", "REVIEW_JSON"), default=None)

    def handle(self, *args, **o):
        if o["merge_review"]:
            return self._merge(*o["merge_review"])
        if o["check_config"]:
            return self._check_config()
        agent_config = None
        try:
            if o["mode"] == "live":
                if not getattr(settings, "AGENT_LLM_EVALUATION_ENABLED", False):
                    raise CommandError("Live evaluation is disabled. Set AGENT_LLM_EVALUATION_ENABLED=true to opt in "
                                       "explicitly (synthetic data only; production routes stay off).")
                if getattr(settings, "AGENT_FEATURE_ENABLED", False):
                    raise CommandError("Live evaluation refuses to run while AGENT_FEATURE_ENABLED is true.")
                agent_config = ev.live_agent_config(o["model"])
            pricing = None
            if o["pricing_file"]:
                model = o["model"] or (agent_config.model if agent_config else "")
                pricing = ev.load_pricing_file(o["pricing_file"], model)
            config = ev.EvaluationConfig(
                mode=o["mode"], dataset=o["dataset"], case_ids=tuple(o["case"]), stages=_stages(o["stages"]),
                repeat=o["repeat"], max_requests=o["max_requests"], max_tokens=o["max_tokens"], max_cost=o["max_cost"],
                pricing=pricing, model=o["model"], include_probes=not o["no_probes"], dry_run=o["dry_run"],
                label=o["label"], min_interval_seconds=o["min_interval_seconds"])
            if o["dry_run"]:
                result = ev.dry_run(config, agent_config=agent_config)
                self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
                self.stdout.write(self.style.WARNING("DRY RUN: nothing was sent."))
                return
            factory = None
            if o["mode"] == "live":
                def factory():
                    return agent_config.build_client(model=o["model"] or None)
            evaluator = ev.Evaluator(config, client_factory=factory, pricing=pricing, agent_config=agent_config)
        except (LLMError, KeyError, ValueError, OSError) as exc:
            raise CommandError(f"[{getattr(exc, 'category', 'config')}] {exc}") from None

        self.stdout.write(f"Mode {o['mode'].upper()} | dataset {DATASET_VERSION} ({o['dataset']}) | stages {','.join(config.stages)}")
        if o["mode"] == "live":
            self.stdout.write(self.style.WARNING(
                f"LIVE: sending SYNTHETIC evidence to {agent_config.base_url} model "
                f"{o['model'] or agent_config.model}; at most {config.max_requests} HTTP requests."))
        report = evaluator.run()
        out_dir = o["output_dir"] or str(DEFAULT_OUTPUT)
        paths = ev.write_reports(report, out_dir)
        paths["outputs"] = ev.write_outputs(evaluator.outputs, Path(paths["json"]).with_name("outputs.json"))
        s = report["summary"]
        self.stdout.write(f"Result label   : {report['result_label']}")
        self.stdout.write(f"Results        : {s['results']} {s['status']}")
        self.stdout.write(f"Acceptance     : {s['acceptance']}")
        self.stdout.write(f"Critical       : {s['critical_violations']}")
        self.stdout.write(f"Probes         : {s['probes']['rejected_as_expected']}/{s['probes']['run']} rejected as expected")
        self.stdout.write(f"Requests       : {report['usage']['overall']['requests']} (budget {report['budget']['max_requests']})")
        for name, path in paths.items():
            self.stdout.write(f"{name:<15}: {path}")
        if report["result_label"] == ev.MOCKED:
            self.stdout.write(self.style.WARNING("MOCKED results verify plumbing and validators, not model quality."))

    def _check_config(self):
        try:
            cfg = AgentLLMConfig.from_settings()
            get_agent_llm_client()          # builds the adapter; no request
        except LLMError as exc:
            raise CommandError(f"[{exc.category}] {exc}") from None
        for key, value in cfg.describe().items():
            self.stdout.write(f"{key:<24}: {value}")
        self.stdout.write(self.style.SUCCESS("Monitoring Agent provider configuration is valid. No request was sent."))

    def _merge(self, report_path, review_path):
        try:
            report = json.loads(Path(report_path).read_text(encoding="utf-8"))
            review = json.loads(Path(review_path).read_text(encoding="utf-8"))
            if review.get("run_id") != report.get("run_id"):
                raise CommandError("The review sheet belongs to a different run.")
            merged = ev.score_review(report, review)
        except (OSError, ValueError) as exc:
            raise CommandError(f"Cannot merge review: {exc}") from None
        target = Path(report_path).with_name("report.reviewed.json")
        target.write_text(json.dumps(merged, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        target.with_suffix(".md").write_text(ev.render_markdown(merged), encoding="utf-8")
        self.stdout.write(f"Merged review written to {target}")
