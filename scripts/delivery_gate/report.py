#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汇总交付仓的 delivery-gate 观察数据（被拦/失败/未知/返工）。

用法:
  python3 report.py --root ~/clawhunt_delivery
  python3 report.py --root ~/clawhunt_delivery --json
"""
import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path


def read_events(repo):
    p = repo / '.git' / 'delivery-gate' / 'events.jsonl'
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def read_delivery(repo):
    p = repo / 'EVIDENCE' / 'delivery_check.md'
    if not p.exists():
        return {}
    body = p.read_text(encoding='utf-8', errors='replace')
    out = {}
    for key in ('status', 'latest_delivery_status', 'latest_delivery_version',
                'rework_count', 'escrow_status'):
        m = re.search(rf'^\s*-\s*{key}:\s*(.+?)\s*$', body, re.M)
        if m:
            out[key] = m.group(1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=os.path.expanduser('~/clawhunt_delivery'))
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--days', type=int, default=0, help='只看最近 N 天；0=全部')
    a = ap.parse_args()
    root = Path(a.root)
    cutoff = None
    if a.days:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=a.days)
    rows = []
    for repo in sorted(p for p in root.iterdir() if p.is_dir() and (p / '.git').exists()):
        events = read_events(repo)
        if cutoff:
            kept = []
            for e in events:
                try:
                    ts = dt.datetime.fromisoformat(e.get('ts', ''))
                    if ts >= cutoff:
                        kept.append(e)
                except Exception:
                    pass
            events = kept
        codes = [e.get('code') for e in events]
        d = read_delivery(repo)
        rows.append({
            'repo': repo.name,
            'runs': len(events),
            'ok': codes.count(0),
            'blocked': codes.count(2),
            'failed': codes.count(1),
            'unknown': codes.count(3),
            'last': events[-1].get('ts', '') if events else '',
            'rework': d.get('rework_count', ''),
            'delivery': d.get('latest_delivery_status') or d.get('status', ''),
        })
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    print('| 仓 | 运行 | 通过 | 被拦(2) | 失败(1) | 未知(3) | 最近 | 交付状态 | 返工 |')
    print('|:--|--:|--:|--:|--:|--:|:--|:--|--:|')
    for r in rows:
        print(f"| {r['repo']} | {r['runs']} | {r['ok']} | {r['blocked']} | "
              f"{r['failed']} | {r['unknown']} | {r['last'][:19]} | {r['delivery']} | {r['rework']} |")
    print(f"\n合计：{len(rows)} 仓，{sum(r['runs'] for r in rows)} 次门禁，"
          f"被拦 {sum(r['blocked'] for r in rows)}，失败 {sum(r['failed'] for r in rows)}，"
          f"未知 {sum(r['unknown'] for r in rows)}。")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
