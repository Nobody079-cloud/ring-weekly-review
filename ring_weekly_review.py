"""Summarize two completed weeks from the account owner's local oura CLI."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HONG_KONG = ZoneInfo("Asia/Hong_Kong")
DAY = timedelta(days=1)
ENDPOINTS = {
    "sleep-periods": "day,type,average_hrv,total_sleep_duration,bedtime_end",
    "readiness": "day,score",
    "stress": "day,stress_high,recovery_high",
}


class ReviewError(Exception):
    """An error that is safe to display without the CLI response or local paths."""


def latest_completed_saturday(now: datetime) -> date:
    yesterday = now.astimezone(HONG_KONG).date() - DAY
    return yesterday - timedelta(days=(yesterday.weekday() - 5) % 7)


def parse_ndjson(stdout: bytes, endpoint: str) -> list[dict]:
    try:
        lines = [line for line in stdout.decode("utf-8").split("\n") if line.strip()]
        documents = [json.loads(line) for line in lines]
    except ValueError:
        raise ReviewError(f"{endpoint} 返回了无法解析的 NDJSON。") from None

    if not documents or any(not isinstance(document, dict) for document in documents):
        raise ReviewError(f"{endpoint} 的 NDJSON 缺少有效记录或分页结束行。")

    *rows, summary = documents
    if (
        summary.get("type") != "summary"
        or summary.get("endpoint") != endpoint
        or summary.get("ok") is not True
        or type(summary.get("count")) is not int
        or summary["count"] != len(rows)
        or any(row.get("type") == "summary" for row in rows)
    ):
        raise ReviewError(f"{endpoint} 的分页未完整结束。")
    return rows


def fetch(endpoint: str, start: date, end: date) -> list[dict]:
    command = [
        "oura", endpoint, "--start", start.isoformat(), "--end", end.isoformat(),
        "--fields", ENDPOINTS[endpoint], "--all",
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=120, check=False)
    except FileNotFoundError:
        raise ReviewError("找不到 oura，请检查安装及 PATH。") from None
    except subprocess.TimeoutExpired:
        raise ReviewError(f"{endpoint} 查询超时，请稍后重试。") from None
    except OSError:
        raise ReviewError("无法启动 oura，请检查可执行文件。") from None

    if result.returncode != 0:
        raise ReviewError(f"{endpoint} 查询失败，请检查 Oura 同步、授权和网络后重试。")
    return parse_ndjson(result.stdout, endpoint)


def parse_day(value: object) -> date:
    if not isinstance(value, str):
        raise ValueError
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError
    return parsed


def dated_rows(rows: list[dict], endpoint: str, start: date, end: date):
    for row in rows:
        try:
            day = parse_day(row.get("day"))
        except ValueError:
            raise ReviewError(f"{endpoint} 返回了无效的 day。") from None
        if start <= day <= end:
            yield day, row


def read_metric(row: dict, field: str) -> float | None:
    value = row.get(field)
    if value is None:
        return None
    if type(value) not in (int, float) or not 0 <= value < math.inf:
        raise ReviewError(f"Oura 返回了无效的 {field}。")
    return float(value)


def overnight_hrv(rows: list[dict], start: date, end: date) -> dict[date, float | None]:
    selected = {}
    for day, row in dated_rows(rows, "sleep-periods", start, end):
        sleep_type = row.get("type")
        if not isinstance(sleep_type, str):
            raise ReviewError("sleep-periods 返回了无效的 type。")
        if sleep_type != "long_sleep":
            continue
        duration = read_metric(row, "total_sleep_duration")
        hrv = read_metric(row, "average_hrv")
        bedtime_end = row.get("bedtime_end")
        if bedtime_end is None:
            ended_at = datetime.min.replace(tzinfo=UTC)
        else:
            try:
                ended_at = datetime.fromisoformat(bedtime_end)
                if ended_at.utcoffset() is None:
                    raise ValueError
            except (TypeError, ValueError):
                raise ReviewError("sleep-periods 返回了无效的 bedtime_end。") from None

        rank = (
            duration if duration is not None else -1,
            ended_at,
            hrv if hrv is not None else -1,
        )
        if day not in selected or rank > selected[day][0]:
            selected[day] = (rank, hrv)
    return {day: record[1] for day, record in selected.items()}


def daily_metrics(
    rows: list[dict], endpoint: str, fields: tuple[str, ...], start: date, end: date
) -> tuple[dict[date, float | None], ...]:
    values = {}
    for day, row in dated_rows(rows, endpoint, start, end):
        record = tuple(read_metric(row, field) for field in fields)
        if day in values and values[day] != record:
            raise ReviewError(f"{endpoint} 返回了互相冲突的同日记录。")
        values[day] = record
    return tuple(
        {day: record[index] for day, record in values.items()}
        for index in range(len(fields))
    )


def summarize(
    values: dict[date, float | None], start: date, end: date, divisor: int
) -> tuple[float | None, int]:
    recorded = [
        value / divisor for day, value in values.items()
        if start <= day <= end and value is not None
    ]
    return (statistics.fmean(recorded), len(recorded)) if recorded else (None, 0)


def render_report(week_ending: date, rows: dict[str, list[dict]]) -> str:
    prior_start = week_ending - 13 * DAY
    prior_end = week_ending - 7 * DAY
    current_start = week_ending - 6 * DAY
    hrv = overnight_hrv(rows["sleep-periods"], prior_start, week_ending)
    (readiness,) = daily_metrics(
        rows["readiness"], "readiness", ("score",), prior_start, week_ending,
    )
    stress, recovery = daily_metrics(
        rows["stress"], "stress", ("stress_high", "recovery_high"), prior_start, week_ending,
    )

    title = f"Ring Weekly Review {week_ending}"
    lines = [
        "---",
        f"title: {title}",
        f"week_ending: {week_ending}",
        "---",
        "",
        f"# {title}",
        "",
        f"- 本期（Current）{current_start} 至 {week_ending}",
        f"- 上期（Previous）{prior_start} 至 {prior_end}",
        "- 时区（Time zone）Asia/Hong_Kong。数据按 Oura API 的 `day` 归入各期。",
        "",
        "## 指标与覆盖（Metrics and coverage）",
        "",
        "| 指标 | 单位 | 本期均值 | 本期覆盖 | 上期均值 | 上期覆盖 | 本期 − 上期 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    metrics = (
        ("夜间 HRV", "ms", hrv, 1),
        ("恢复准备度 (Readiness)", "分", readiness, 1),
        ("日间高压力 (Daytime Stress)", "min/日", stress, 60),
        ("日间恢复 (Daytime Recovery)", "min/日", recovery, 60),
    )
    for label, unit, data, divisor in metrics:
        current, current_count = summarize(data, current_start, week_ending, divisor)
        prior, prior_count = summarize(data, prior_start, prior_end, divisor)
        current_text = "—" if current is None else f"{current:.1f}"
        prior_text = "—" if prior is None else f"{prior:.1f}"
        delta = "—"
        if current is not None and prior is not None:
            difference = round(current - prior, 1)
            delta = "0.0" if difference == 0 else f"{difference:+.1f}"
        lines.append(
            f"| {label} | {unit} | {current_text} | {current_count}/7 | "
            f"{prior_text} | {prior_count}/7 | {delta} |"
        )
    lines.extend([
        "",
        "覆盖为该指标有值的天数。均值只用有值的日期，0 是有效值，— 表示缺失或无法比较。",
        "",
        "## 手记（Notes）",
        "",
    ])
    return "\n".join(lines) + "\n"


def write_new_note(destination: Path, report: str) -> bool:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", prefix=".ring-weekly-review-",
        suffix=".tmp", dir=destination.parent,
    ) as pending:
        pending.write(report)
        pending.flush()
        os.fsync(pending.fileno())
        # A hard link publishes the complete file without replacing an existing name.
        try:
            os.link(pending.name, destination)
        except FileExistsError:
            return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成供本人查看的本地 Oura 周报。")
    parser.add_argument("--output-dir", type=Path, required=True, help="私有本地 Obsidian 文件夹")
    parser.add_argument("--week-ending", metavar="YYYY-MM-DD", help="补跑指定已结束的周六")
    args = parser.parse_args(argv)

    last_saturday = latest_completed_saturday(datetime.now(UTC))
    week_ending = last_saturday
    if args.week_ending is not None:
        try:
            week_ending = parse_day(args.week_ending)
        except ValueError:
            parser.error("--week-ending 必须使用 YYYY-MM-DD。")
        if (
            week_ending.weekday() != 5
            or week_ending > last_saturday
            or week_ending < date.min + 14 * DAY
        ):
            parser.error("--week-ending 必须是已结束且可计算两周窗口的周六。")

    try:
        output_dir = args.output_dir.expanduser().resolve()
        if output_dir.is_relative_to(Path(__file__).resolve().parent):
            parser.error("--output-dir 必须位于脚本所在目录之外。")
        destination = output_dir / f"{week_ending}.md"
        created = False
        if not os.path.lexists(destination):
            # The CLI recommends one extra day at each edge across these endpoints.
            start = week_ending - 14 * DAY
            end = week_ending + DAY
            rows = {endpoint: fetch(endpoint, start, end) for endpoint in ENDPOINTS}
            created = write_new_note(destination, render_report(week_ending, rows))
    except ReviewError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, RuntimeError):
        print("无法写入周报，请检查输出目录及文件系统。", file=sys.stderr)
        return 1

    if created:
        print(f"已建立 {destination.name}。")
    else:
        print(f"{destination.name} 已存在，保留原内容。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
