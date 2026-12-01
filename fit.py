"""tetherflow fit - thin CLI wrapper around planner.fit_advisor."""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from planner.fit_advisor import fit_model

def main():
    p = argparse.ArgumentParser(prog="tetherflow fit", description="Check if a GGUF model fits, and how to split it.")
    p.add_argument("model", help="Path to .gguf file, e.g. models/Qwen2.5-3B-Instruct-Q4_K_M.gguf")
    p.add_argument("--ctx", type=int, default=None, help="Context length, default from tetherflow.toml (2048)")
    p.add_argument("--cpu-only", action="store_true", help="Ignore GPU, plan CPU+phone only")
    p.add_argument("--dry-run", action="store_true", help="Print the plan only, start nothing")
    p.add_argument("--mock", action="store_true", help="Use mock devices, no hardware needed (same as TETHERFLOW_MOCK=1)")
    p.add_argument("--json", action="store_true", help="Print only the SplitPlan JSON")
    args = p.parse_args()
    if args.mock:
        import os
        os.environ["TETHERFLOW_MOCK"] = "1"
    plan = fit_model(args.model, ctx=args.ctx, cpu_only=args.cpu_only)
    if args.json:
        print(json.dumps(plan.model_dump(), indent=2))
    else:
        print(json.dumps(plan.model_dump(), indent=2))
        print(f"FIT: {plan.fit} - {plan.reason}")
        for w in plan.warnings:
            print(f"WARN: {w}")
    if plan.fit == "does_not_fit":
        sys.exit(2)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())