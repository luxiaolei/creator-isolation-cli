#!/usr/bin/env python3
"""Zero-dependency multi-account creator isolation CLI and pre-publish hard fuse.

Core guarantees:
- Physical browser profile isolation via per-account `profile_id` and `user_data_dir`
- Single-process serial execution mutex via `fcntl.flock` (exit code 6 when busy)
- Pre-publish identity anchor verification (hard abort with exit code 2 on ID/nickname mismatch)
- Mandatory ephemeral browser session teardown and zero cross-account interaction policy
- Built-in GB 45438-2025 synthetic/AIGC content explicit declaration check
- Normalized 16-column creator metrics CSV export
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as dt
import fcntl
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_REGISTRY_PATH = PROJECT_ROOT / "accounts.json"
EXAMPLE_REGISTRY_PATH = PROJECT_ROOT / "examples" / "accounts.example.json"

EXIT_OK = 0
EXIT_GENERIC_ERROR = 1
EXIT_IDENTITY_MISMATCH = 2
EXIT_ACCOUNT_INACTIVE = 3
EXIT_FILE_MISSING = 4
EXIT_INVALID_ARGS = 5
EXIT_LOCK_BUSY = 6

DEFAULT_DRIVER_COMMAND = ["npx", "playwright", "test", "--payload={payload_json}"]

METRICS_COLUMNS = [
    "content_id",
    "account_key",
    "creator_id",
    "topic",
    "publish_time",
    "plays",
    "bounce_2s",
    "completion_5s",
    "completion_full",
    "avg_watch_s",
    "likes",
    "comments",
    "shares",
    "saves",
    "new_followers",
    "collected_at",
]


class CreatorIsolationError(Exception):
    exit_code: int = EXIT_GENERIC_ERROR


class IdentityMismatchError(CreatorIsolationError):
    exit_code = EXIT_IDENTITY_MISMATCH


class AccountNotActiveError(CreatorIsolationError):
    exit_code = EXIT_ACCOUNT_INACTIVE


class VideoFileMissingError(CreatorIsolationError):
    exit_code = EXIT_FILE_MISSING


class InvalidArgumentError(CreatorIsolationError):
    exit_code = EXIT_INVALID_ARGS


class BrowserLockBusyError(CreatorIsolationError):
    exit_code = EXIT_LOCK_BUSY


def resolve_project_path(raw_path: str | Path, base: Path = PROJECT_ROOT) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else (base / path)


def load_registry(registry_path: Path | None = None) -> dict[str, Any]:
    env_override = os.environ.get("CREATOR_ACCOUNTS_REGISTRY")
    path = registry_path or (Path(env_override) if env_override else DEFAULT_REGISTRY_PATH)
    if not path.is_file():
        raise CreatorIsolationError(
            f"Accounts registry not found: {path}. "
            f"Copy '{EXAMPLE_REGISTRY_PATH.name}' to 'accounts.json' or pass --registry."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CreatorIsolationError(f"Invalid JSON in accounts registry '{path}': {exc}") from exc
    if not isinstance(data, dict) or "accounts" not in data or "global_rules" not in data:
        raise CreatorIsolationError(f"Invalid accounts registry schema in '{path}': missing 'accounts' or 'global_rules'.")
    return data


def get_account(registry: dict[str, Any], account_key: str) -> dict[str, Any]:
    accounts = registry.get("accounts", {})
    if account_key not in accounts:
        known = ", ".join(sorted(accounts.keys())) or "<empty>"
        raise InvalidArgumentError(f"Unknown account '{account_key}'. Registered accounts: {known}")
    return accounts[account_key]


def validate_account_active(account: dict[str, Any]) -> None:
    status = account.get("status")
    key = account.get("account_key", "unknown")
    if status != "active":
        raise AccountNotActiveError(
            f"Account '{key}' is not active (status='{status}'). "
            "Complete manual sign-in inside the isolated profile and set status='active' in your registry."
        )
    if not str(account.get("expected_creator_id") or "").strip():
        raise AccountNotActiveError(
            f"Account '{key}' is missing 'expected_creator_id' anchor; refusing to proceed."
        )


def verify_identity_anchor(
    account: dict[str, Any],
    observed_creator_id: str | None,
    observed_nickname: str | None = None,
) -> None:
    """Hard fuse: raises IdentityMismatchError (exit 2) on any creator ID or nickname mismatch."""
    expected_id = str(account.get("expected_creator_id") or "").strip()
    expected_nick = str(account.get("expected_nickname") or "").strip()
    got_id = str(observed_creator_id or "").strip()
    got_nick = str(observed_nickname or "").strip()

    if not expected_id:
        raise IdentityMismatchError("Missing expected_creator_id in account registry; hard fuse triggered.")
    if not got_id or got_id != expected_id:
        raise IdentityMismatchError(
            f"Creator ID mismatch! expected='{expected_id}', observed='{got_id or 'EMPTY'}' "
            f"(account='{account.get('account_key')}'). Hard abort (exit {EXIT_IDENTITY_MISMATCH})."
        )
    if expected_nick and got_nick and got_nick != expected_nick:
        raise IdentityMismatchError(
            f"Creator nickname mismatch! expected='{expected_nick}', observed='{got_nick}' "
            f"(account='{account.get('account_key')}'). Hard abort (exit {EXIT_IDENTITY_MISMATCH})."
        )


def validate_schedule_iso(schedule: str | None) -> str | None:
    if not schedule:
        return None
    try:
        parsed = dt.datetime.fromisoformat(schedule)
    except ValueError as exc:
        raise InvalidArgumentError(
            f"Invalid --schedule ISO-8601 timestamp '{schedule}'. Expected e.g. '2026-12-06T19:00:00+08:00'."
        ) from exc
    return parsed.isoformat()


def parse_tags(raw_tags: str) -> list[str]:
    tags = [t.strip().lstrip("#") for t in raw_tags.split(",") if t.strip().lstrip("#")]
    if not tags:
        raise InvalidArgumentError("At least one hashtag must be provided via --tags.")
    return tags


@contextlib.contextmanager
def acquire_browser_lock(lock_path: Path, non_blocking: bool = True) -> Iterator[Path]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if non_blocking else 0)
    try:
        try:
            fcntl.flock(fd, flags)
        except BlockingIOError as exc:
            raise BrowserLockBusyError(
                f"Serial browser lock is busy: {lock_path}. Another isolated creator task is running."
            ) from exc
        os.ftruncate(fd, 0)
        os.write(fd, f"pid={os.getpid()}\n".encode("utf-8"))
        yield lock_path
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def resolve_driver_command(global_rules: dict[str, Any], payload_str: str) -> list[str]:
    env_driver = os.environ.get("CREATOR_ISOLATION_DRIVER", "").strip()
    if env_driver:
        raw_template = shlex.split(env_driver)
    else:
        configured = global_rules.get("driver_command")
        if isinstance(configured, list) and configured and all(isinstance(x, str) for x in configured):
            raw_template = list(configured)
        else:
            raw_template = list(DEFAULT_DRIVER_COMMAND)

    rendered: list[str] = []
    injected = False
    for token in raw_template:
        if "{payload_json}" in token:
            rendered.append(token.replace("{payload_json}", payload_str))
            injected = True
        else:
            rendered.append(token)
    if not injected:
        rendered.append(payload_str)
    return rendered


def build_publish_payload(
    account: dict[str, Any],
    video_path: Path,
    title: str,
    tags: list[str],
    schedule_iso: str | None,
    aigc: bool,
    cleanup_policy: str,
) -> str:
    payload = {
        "action": "publish",
        "platform": str(account.get("platform") or "generic"),
        "profileId": str(account["profile_id"]),
        "userDataDir": str(account.get("user_data_dir") or f".profiles/{account['account_key']}"),
        "sessionLabel": str(account.get("session_label") or f"iso-{account['account_key']}"),
        "expectedCreatorId": str(account["expected_creator_id"]),
        "expectedNickname": str(account.get("expected_nickname") or ""),
        "videoPath": str(video_path.resolve()),
        "title": title,
        "tags": tags,
        "scheduleIso": schedule_iso,
        "aigcDeclaration": bool(aigc),
        "mismatchExitCode": EXIT_IDENTITY_MISMATCH,
        "cleanupPolicy": cleanup_policy,
        "abortMarker": "HARD_ABORT_IDENTITY_MISMATCH",
    }
    return json.dumps(payload, ensure_ascii=False)


def build_stats_payload(account: dict[str, Any], cleanup_policy: str) -> str:
    payload = {
        "action": "stats",
        "platform": str(account.get("platform") or "generic"),
        "profileId": str(account["profile_id"]),
        "userDataDir": str(account.get("user_data_dir") or f".profiles/{account['account_key']}"),
        "sessionLabel": str(account.get("session_label") or f"iso-{account['account_key']}"),
        "expectedCreatorId": str(account["expected_creator_id"]),
        "expectedNickname": str(account.get("expected_nickname") or ""),
        "mismatchExitCode": EXIT_IDENTITY_MISMATCH,
        "cleanupPolicy": cleanup_policy,
        "abortMarker": "HARD_ABORT_IDENTITY_MISMATCH",
        "targets": ["creator_home", "content_manage", "analytics_content"],
    }
    return json.dumps(payload, ensure_ascii=False)


def normalize_stats_to_csv(
    account_key: str,
    creator_id: str,
    records: list[dict[str, Any]],
    out_dir: Path,
    week_label: str | None = None,
) -> Path:
    """Write normalized creator retention & engagement metrics to `<out_dir>/<week>_<account>.csv`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if not week_label:
        iso_year, iso_week, _ = dt.date.today().isocalendar()
        week_label = f"{iso_year}-W{iso_week:02d}"
    csv_path = out_dir / f"{week_label}_{account_key}.csv"
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=METRICS_COLUMNS)
        writer.writeheader()
        for rec in records:
            row = {col: rec.get(col, "UNKNOWN") for col in METRICS_COLUMNS}
            for k, v in list(row.items()):
                if v is None or v == "":
                    row[k] = "UNKNOWN"
            row["account_key"] = account_key
            row["creator_id"] = creator_id
            row["collected_at"] = rec.get("collected_at") or now_iso
            writer.writerow(row)
    return csv_path


def cmd_accounts(args: argparse.Namespace, registry: dict[str, Any]) -> int:
    accounts = registry["accounts"]
    if args.json:
        print(json.dumps({"global_rules": registry["global_rules"], "accounts": accounts}, ensure_ascii=False, indent=2))
        return EXIT_OK
    print(f"{'KEY':<14} {'PLATFORM':<10} {'STATUS':<18} {'PROFILE':<18} {'CREATOR_ID':<20} {'NICKNAME':<20} {'GROUP'}")
    for key, acc in accounts.items():
        print(
            f"{key:<14} {str(acc.get('platform', 'generic')):<10} {str(acc.get('status')):<18} "
            f"{str(acc.get('profile_id')):<18} "
            f"{str(acc.get('expected_creator_id') or 'UNBOUND'):<20} "
            f"{str(acc.get('expected_nickname') or 'UNBOUND'):<20} "
            f"{acc.get('channel_group', '')}"
        )
    return EXIT_OK


def cmd_publish(args: argparse.Namespace, registry: dict[str, Any], base_dir: Path) -> int:
    account = get_account(registry, args.account)
    validate_account_active(account)

    video_path = Path(args.video).expanduser()
    if not video_path.is_file():
        raise VideoFileMissingError(f"Video file not found: {video_path}")

    tags = parse_tags(args.tags)
    schedule_iso = validate_schedule_iso(args.schedule)
    rules = registry["global_rules"]
    aigc_enabled = bool(args.aigc or account.get("aigc_default", rules.get("require_aigc_compliance_check", True)))
    lock_path = resolve_project_path(rules["lock_file"], base=base_dir)
    cleanup_policy = str(rules.get("cleanup_space_policy", "ephemeral_context_close"))

    with acquire_browser_lock(lock_path, non_blocking=True):
        payload_str = build_publish_payload(
            account=account,
            video_path=video_path,
            title=args.title,
            tags=tags,
            schedule_iso=schedule_iso,
            aigc=aigc_enabled,
            cleanup_policy=cleanup_policy,
        )
        driver_cmd = resolve_driver_command(rules, payload_str)
        plan = {
            "mode": "dry_run" if args.dry_run else "execute",
            "account_key": account["account_key"],
            "platform": account.get("platform", "generic"),
            "profile_id": account["profile_id"],
            "user_data_dir": account.get("user_data_dir", f".profiles/{account['account_key']}"),
            "session_label": account.get("session_label", f"iso-{account['account_key']}"),
            "lock_file": str(lock_path),
            "identity_anchor": {
                "expected_creator_id": account["expected_creator_id"],
                "expected_nickname": account.get("expected_nickname"),
                "mismatch_exit_code": rules.get("mismatch_exit_code", EXIT_IDENTITY_MISMATCH),
            },
            "video_path": str(video_path.resolve()),
            "title": args.title,
            "tags": tags,
            "schedule_iso": schedule_iso,
            "aigc_compliance_checked": aigc_enabled,
            "cleanup_space_policy": cleanup_policy,
            "cross_interaction_policy": rules.get("cross_interaction_policy", "FORBIDDEN_NO_MUTUAL_FOLLOW_LIKE_COMMENT"),
            "driver_command": driver_cmd,
        }
        if args.dry_run:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return EXIT_OK

        proc = subprocess.run(driver_cmd, check=False)
        return proc.returncode


def cmd_stats(args: argparse.Namespace, registry: dict[str, Any], base_dir: Path) -> int:
    account = get_account(registry, args.account)
    validate_account_active(account)

    rules = registry["global_rules"]
    lock_path = resolve_project_path(rules["lock_file"], base=base_dir)
    metrics_dir = resolve_project_path(rules["metrics_output_dir"], base=base_dir)
    if args.week:
        week_label = args.week
    else:
        iso_year, iso_week, _ = dt.date.today().isocalendar()
        week_label = f"{iso_year}-W{iso_week:02d}"
    target_csv = metrics_dir / f"{week_label}_{account['account_key']}.csv"
    cleanup_policy = str(rules.get("cleanup_space_policy", "ephemeral_context_close"))

    with acquire_browser_lock(lock_path, non_blocking=True):
        payload_str = build_stats_payload(account, cleanup_policy=cleanup_policy)
        driver_cmd = resolve_driver_command(rules, payload_str)
        plan = {
            "mode": "dry_run" if args.dry_run else "execute",
            "account_key": account["account_key"],
            "platform": account.get("platform", "generic"),
            "profile_id": account["profile_id"],
            "user_data_dir": account.get("user_data_dir", f".profiles/{account['account_key']}"),
            "session_label": account.get("session_label", f"iso-{account['account_key']}"),
            "lock_file": str(lock_path),
            "identity_anchor": {
                "expected_creator_id": account["expected_creator_id"],
                "expected_nickname": account.get("expected_nickname"),
                "mismatch_exit_code": rules.get("mismatch_exit_code", EXIT_IDENTITY_MISMATCH),
            },
            "metrics_output_csv": str(target_csv),
            "metrics_columns": METRICS_COLUMNS,
            "cleanup_space_policy": cleanup_policy,
            "driver_command": driver_cmd,
        }
        if args.dry_run:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return EXIT_OK

        proc = subprocess.run(driver_cmd, check=False)
        return proc.returncode


def cmd_verify_anchor(args: argparse.Namespace, registry: dict[str, Any]) -> int:
    account = get_account(registry, args.account)
    validate_account_active(account)
    verify_identity_anchor(account, args.observed_id, args.observed_nick)
    print(
        json.dumps(
            {
                "verified": True,
                "account": args.account,
                "creator_id": args.observed_id,
                "nickname": args.observed_nick,
            },
            ensure_ascii=False,
        )
    )
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="creator-isolation-cli",
        description="Multi-account creator publishing guard with physical browser profile isolation and identity hard fuse.",
    )
    parser.add_argument("--registry", type=Path, default=None, help="Path to accounts registry JSON")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_acc = sub.add_parser("accounts", help="List registered creator accounts, isolated profiles, and statuses")
    p_acc.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_pub = sub.add_parser("publish", help="Validate identity/AIGC/lock rules and run isolated publish workflow")
    p_pub.add_argument("--account", required=True, help="Account key (e.g. brand_alpha)")
    p_pub.add_argument("--video", required=True, help="Path to local MP4 video file")
    p_pub.add_argument("--title", required=True, help="Video caption/title")
    p_pub.add_argument("--tags", required=True, help="Comma-separated hashtags (with or without #)")
    p_pub.add_argument("--schedule", default=None, help="Optional ISO-8601 schedule timestamp")
    p_pub.add_argument("--aigc", action="store_true", help="Enforce GB 45438-2025 synthetic media explicit label")
    p_pub.add_argument("--dry-run", action="store_true", help="Print verified isolation execution plan without side effects")

    p_st = sub.add_parser("stats", help="Run isolated analytics pull workflow into normalized 16-column CSV")
    p_st.add_argument("--account", required=True, help="Account key (e.g. brand_alpha)")
    p_st.add_argument("--week", default=None, help="Optional ISO week label override (e.g. 2026-W49)")
    p_st.add_argument("--dry-run", action="store_true", help="Print verified stats plan without side effects")

    p_ver = sub.add_parser("verify-anchor", help="Verify observed page creator ID/nickname against registry anchor")
    p_ver.add_argument("--account", required=True, help="Account key")
    p_ver.add_argument("--observed-id", required=True, help="Observed creator handle/unique_id from creator studio DOM")
    p_ver.add_argument("--observed-nick", default=None, help="Optional observed creator display name from DOM")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        registry_path = args.registry
        registry = load_registry(registry_path)
        base_dir = registry_path.resolve().parent if registry_path else PROJECT_ROOT
        if args.subcommand == "accounts":
            return cmd_accounts(args, registry)
        if args.subcommand == "publish":
            return cmd_publish(args, registry, base_dir=base_dir)
        if args.subcommand == "stats":
            return cmd_stats(args, registry, base_dir=base_dir)
        if args.subcommand == "verify-anchor":
            return cmd_verify_anchor(args, registry)
        raise InvalidArgumentError(f"Unsupported subcommand: {args.subcommand}")
    except CreatorIsolationError as exc:
        print(f"ERROR [{exc.exit_code}]: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
