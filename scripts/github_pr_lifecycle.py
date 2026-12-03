"""Publish or inspect a verified fixture PR using an operator-approved policy."""

import argparse
import json
import os
from pathlib import Path

from patchpilot.github_pr import GitHubPRClient, PRPolicy, publish, revise, reviews


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("publish").add_argument("--run-id", required=True, type=int)
    commands.add_parser("reviews").add_argument("--number", required=True, type=int)
    revision = commands.add_parser("revise")
    revision.add_argument("--number", required=True, type=int)
    revision.add_argument("--head-sha", required=True)
    args = parser.parse_args()
    policy = PRPolicy(**json.loads(args.policy.read_text(encoding="utf-8")))
    client = GitHubPRClient(os.environ.get("PATCHPILOT_GITHUB_TOKEN"))
    if args.command == "publish":
        result = publish(client, policy, args.run_id)
        value = {"number":result["number"], "url":result["html_url"], "head_sha":result["head"]["sha"]}
    else:
        if args.number < 1:
            parser.error("Invalid PR number")
        value = (revise(client, policy, args.number, args.head_sha) if args.command == "revise"
                 else reviews(client, policy, args.number))
    print(json.dumps(value, indent=2))


if __name__ == "__main__":
    main()
