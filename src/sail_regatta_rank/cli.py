"""Command-line interface for sail_regatta_rank."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Sequence

from .http_api import create_http_server
from .rank_orchestrator import SailRegattaOrchestrator


def _load_json_file(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sail-regatta-rank",
        description="Harbor regatta training route ranking, sector mixing, and gust rerank CLI",
    )
    parser.add_argument(
        "--db-path",
        default=os.environ.get("SAIL_DB_PATH", ":memory:"),
        help="SQLite WAL database path (default: $SAIL_DB_PATH or :memory:)",
    )
    parser.add_argument(
        "--config-dir",
        default=os.environ.get("SAIL_CONFIG_DIR"),
        help="Directory containing regatta_policy.json and sea_legs_seed.json",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    demo_cmd = sub.add_parser("demo", help="Run end-to-end sample ranking and evaluation demo")
    demo_cmd.add_argument("--sample-dir", default=None, help="Override sample_data directory")

    deg_cmd = sub.add_parser("degraded", help="Run dirty-data and degraded edge-case suite")
    deg_cmd.add_argument("--sample-dir", default=None, help="Override sample_data directory")

    rank_cmd = sub.add_parser("rank", help="Rank candidate sea legs from a JSON request file")
    rank_cmd.add_argument("--input", required=True, help="Path to JSON input payload")
    rank_cmd.add_argument("--top-k", type=int, default=5, help="Number of final diversified slots")

    policy_cmd = sub.add_parser("policy", help="Inspect, publish, or roll back regatta policies")
    policy_sub = policy_cmd.add_subparsers(dest="policy_action", required=True)
    policy_sub.add_parser("show", help="Show active regatta policy")
    pub_cmd = policy_sub.add_parser("publish", help="Publish a new regatta policy JSON")
    pub_cmd.add_argument("--input", required=True, help="Path to policy publish JSON")
    rb_cmd = policy_sub.add_parser("rollback", help="Roll back to a prior policy version")
    rb_cmd.add_argument("--expected-version", type=int, required=True)
    rb_cmd.add_argument("--target-version", type=int, required=True)
    rb_cmd.add_argument("--note", default="cli rollback")

    eval_cmd = sub.add_parser("eval", help="Run offline NDCG@K and sector diversity evaluation")
    eval_cmd.add_argument("--input", required=True, help="Path to evaluation queries JSON")
    eval_cmd.add_argument("--k", type=int, default=5)

    serve_cmd = sub.add_parser("serve", help="Start standard-library ThreadingHTTPServer")
    serve_cmd.add_argument("--host", default=os.environ.get("SAIL_HOST", "0.0.0.0"))
    serve_cmd.add_argument("--port", type=int, default=int(os.environ.get("SAIL_PORT", "8000")))

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    orch = SailRegattaOrchestrator(db_path=args.db_path, config_dir=args.config_dir)

    try:
        if args.command == "demo":
            result = orch.run_demo(sample_dir=args.sample_dir)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "degraded":
            result = orch.run_degraded(sample_dir=args.sample_dir)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "rank":
            payload = _load_json_file(args.input)
            res = orch.rank_regatta_routes(
                raw_request=payload.get("request", payload),
                candidate_legs=payload.get("candidates"),
                gale_warnings=payload.get("gale_warnings", []),
                top_k=args.top_k,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.command == "policy":
            if args.policy_action == "show":
                print(json.dumps(orch.policy_vault.get_active_policy().to_dict(), ensure_ascii=False, indent=2))
                return 0
            if args.policy_action == "publish":
                payload = _load_json_file(args.input)
                receipt = orch.publish_policy(payload)
                print(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))
                return 0
            if args.policy_action == "rollback":
                receipt = orch.rollback_policy(
                    {
                        "expected_version": args.expected_version,
                        "target_version": args.target_version,
                        "note": args.note,
                    }
                )
                print(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))
                return 0

        if args.command == "eval":
            payload = _load_json_file(args.input)
            queries = payload.get("queries", []) if isinstance(payload, dict) else payload
            summary = orch.evaluate_offline(queries, k=args.k)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0

        if args.command == "serve":
            server, _ = create_http_server(host=args.host, port=args.port, orchestrator=orch)
            print(f"sail_regatta_rank listening on http://{args.host}:{args.port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            return 0
    finally:
        orch.close()

    return 1


if __name__ == "__main__":
    sys.exit(main())
