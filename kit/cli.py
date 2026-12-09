import argparse
import json
import os
import sys
from pathlib import Path

from kit.features import FEATURES
from kit.runner import Runner, load_profile


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["gate"]:
        from kit.gate import main as gate
        return gate(argv[1:])
    if argv[:1] == ["report"]:
        from kit.report import main as report
        return report(argv[1:])
    parser = argparse.ArgumentParser(description="Plan and apply owned agent configuration changes.")
    parser.add_argument("command", choices=("plan", "apply", "status", "verify", "remove", "doctor", "inventory", "gate", "report"))
    parser.add_argument("feature", nargs="?", choices=tuple(FEATURES))
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--override", type=Path, help="override profile (default: profile.local.toml beside the base)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--all", action="store_true", help="remove every recorded feature for every provider")
    args = parser.parse_args(argv)
    if args.command == "remove" and ((args.feature is None and not args.all) or
                                     (args.feature is not None and args.all)):
        parser.error("remove requires either a feature or --all")
    if args.command != "remove" and args.feature is not None:
        parser.error("feature is only valid with remove")
    if args.all and args.command != "remove":
        parser.error("--all is only valid with remove")
    home = Path(os.environ["HOME"])
    profile_path = args.profile or home / ".config/agent-context-kit/profile.toml"
    try:
        # Removal needs only the ownership ledger, even if the profile is gone.
        profile = {} if args.command == "remove" else load_profile(profile_path, home, args.override)
        dry_run = args.dry_run or args.command not in {"apply", "remove"}
        runner = Runner(home, profile, dry_run, args.force)
        if args.command == "doctor":
            print(json.dumps(runner.doctor(), indent=2))
            return 0
        if args.command == "inventory":
            print(json.dumps(runner.inventory(), indent=2))
            return 0
        if args.command == "remove":
            if args.all:
                statuses = runner.planner.remove_all()
                results = [{"provider": provider, "feature": feature, "status": status}
                           for (feature, provider), status in statuses.items()]
            else:
                statuses = runner.planner.remove(args.feature)
                results = [{"provider": provider, "feature": args.feature, "status": status} for provider, status in statuses.items()]
        else:
            results = runner.run(args.command)
        for message in runner.planner.recovery:
            print(message)
        for result in results:
            detail = result.get("detail", "")
            print(f'{result["provider"]}:{result["feature"]}: {result["status"]}' + (f" ({detail})" if detail else ""))
        if args.command in {"plan", "apply", "remove"}:
            if runner.planner.diffs:
                print("".join(runner.planner.diffs), end="")
            print(f"{runner.planner.count} changes" if runner.planner.count else "no changes")
        return int(any(result["status"] == "error" for result in results))
    except Exception as error:
        print(f"agent-context-kit: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
