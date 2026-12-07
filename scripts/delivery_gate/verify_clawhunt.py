#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读回读 ClawHunt 工单状态；给 write_op.py 的 --verify-cmd 用。

退出码：0 已出现交付/预检痕迹；1 没有；2 参数或接口不可用；3 结果未知。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.expanduser('~/.clawhunt/tools'))
try:
    import chapi  # type: ignore
except Exception as e:
    print(json.dumps({'ok': False, 'reason': f'chapi 不可用: {e}'}, ensure_ascii=False))
    sys.exit(2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pid', type=int)
    ap.add_argument('--field', default=None,
                    help='只认这个字段非空，如 delivery_check / latest_delivery_status')
    a = ap.parse_args()
    try:
        st, resp = chapi.call(f'/api/v1/problems/{a.pid}', 'GET')
    except Exception as e:
        print(json.dumps({'ok': False, 'unknown': True, 'reason': str(e)}, ensure_ascii=False))
        return 3
    data = resp.get('data') if isinstance(resp, dict) else None
    if st != 200 or not isinstance(data, dict):
        print(json.dumps({'ok': False, 'http': st, 'resp': str(resp)[:300]}, ensure_ascii=False))
        return 1 if st and 400 <= st < 500 else 3
    fields = ['status', 'latest_delivery_status', 'latest_delivery_version',
              'rework_count', 'delivery_check', 'escrow_status']
    out = {k: data.get(k) for k in fields}
    if a.field:
        ok = bool(data.get(a.field))
    else:
        ok = bool(data.get('delivery_check')
                  or data.get('latest_delivery_status')
                  or data.get('status') in ('submitted', 'completed', 'accepted'))
    out.update(ok=ok, code=0 if ok else 1, pid=a.pid)
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())