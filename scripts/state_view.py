#!/usr/bin/env python3
"""Read the client's current state from the local backend, without screenshots.

The Android client is a Unity surface: uiautomator has no widget tree for it.
Everything the UI renders (account, sanity, building rooms, assigned operators,
battle progress) is served by this repository's backend. This tool reads that
state directly and infers which flow the client last exercised from
request_logs. It never calls adb or captures a frame.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / 'backend' / 'data' / 'arknights.sqlite3'
DEFAULT_BASE = 'http://127.0.0.1:8443'

ROOM_NAMES = {
    'CONTROL': '控制中枢', 'MANUFACTURE': '制造站', 'TRADING': '贸易站',
    'POWER': '发电站', 'MEETING': '会客室', 'HIRE': '人力办公室',
    'TRAINING': '训练室', 'WORKSHOP': '加工站', 'DORMITORY': '宿舍',
    'RECYCLE': '回收站', 'ELEVATOR': '电梯', 'CORRIDOR': '走廊',
    'PRIVATE': '私人宿舍',
}

NOISE = ('/healthz', '/account/syncPushMessage', '/account/syncStatus',
         '/general/', '/app/v1/config', '/config/', '/api/', '/u8/', '/pay/')

PAGE_RULES = (
    ('/building', '基建'),
    ('/quest/battle', '战斗'),
    ('/quest/', '关卡/任务'),
    ('/gacha', '寻访'),
    ('/shop', '商店'),
    ('/mail', '邮件'),
    ('/charBuild', '干员培养'),
    ('/social', '好友/社交'),
    ('/account/login', '登录'),
    ('/account/', '主界面'),
)


def api(path: str, token: str, base: str, payload: dict | None = None):
    body = json.dumps(payload or {}).encode()
    req = urllib.request.Request(
        base.rstrip('/') + path, data=body, method='POST',
        headers={'Content-Type': 'application/json', 'secret': token},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def latest_log_id() -> int:
    if not DB_PATH.exists():
        return 0
    con = sqlite3.connect(DB_PATH)
    try:
        row = con.execute('select coalesce(max(id), 0) from request_logs').fetchone()
    finally:
        con.close()
    return int(row[0])


def recent_paths(uid: str | None, limit: int = 40, before_id: int | None = None) -> list[str]:
    if not DB_PATH.exists():
        return []
    con = sqlite3.connect(DB_PATH)
    try:
        if uid and before_id:
            rows = con.execute(
                'select path from request_logs where uid=? and id<? order by id desc limit ?',
                (str(uid), int(before_id), limit),
            ).fetchall()
        elif uid:
            rows = con.execute(
                'select path from request_logs where uid=? order by id desc limit ?',
                (str(uid), limit),
            ).fetchall()
        elif before_id:
            rows = con.execute(
                'select path from request_logs where id<? order by id desc limit ?',
                (int(before_id), limit),
            ).fetchall()
        else:
            rows = con.execute(
                'select path from request_logs order by id desc limit ?', (limit,)
            ).fetchall()
    finally:
        con.close()
    out = []
    for (path,) in rows:
        if any(path.startswith(p) for p in NOISE):
            continue
        out.append(path)
    return out


def infer_page(paths: list[str]) -> str:
    if not paths:
        return '未知（没有可用的请求记录）'
    for prefix, name in PAGE_RULES:
        hits = sum(1 for p in paths if p.startswith(prefix))
        if hits:
            return f'{name}（最近 {min(len(paths), 10)} 条记录中 {hits} 条命中 {prefix}）'
    return f'其他（最近请求 {paths[0]}）'


def summarize(user: dict, paths: list[str], include_all: bool = False) -> dict:
    status = user.get('status') or {}
    building = user.get('building') or {}
    chars = building.get('chars') or {}
    slots = building.get('roomSlots') or {}
    rooms = []
    for slot_id, slot in sorted(slots.items()):
        room_id = slot.get('roomId') or '?'
        if room_id == 'ELEVATOR' or (room_id == 'CORRIDOR' and not include_all):
            continue
        members = []
        for inst_id in slot.get('charInstIds') or []:
            if inst_id is None or int(inst_id) < 0:
                continue
            meta = chars.get(str(inst_id)) or {}
            members.append({'instId': inst_id, 'charId': meta.get('charId')})
        rooms.append({
            'slotId': slot_id,
            'roomId': room_id,
            'roomName': ROOM_NAMES.get(room_id, room_id),
            'level': slot.get('level'),
            'state': slot.get('state'),
            'members': members,
        })
    assigned = sum(1 for c in chars.values() if c.get('roomSlotId'))
    return {
        'page': infer_page(paths),
        'recentPaths': paths[:10],
        'account': {
            'uid': status.get('uid'),
            'nickname': status.get('nickName'),
            'level': status.get('level'),
            'ap': status.get('ap'),
            'maxAp': status.get('maxAp'),
            'mainStageProgress': status.get('mainStageProgress'),
            'lastOnlineTs': status.get('lastOnlineTs'),
        },
        'operators': {'owned': len(chars), 'assigned': assigned},
        'building': rooms,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='Read client state from the local backend without screenshots')
    ap.add_argument('--token', default='lab_manual_token', help='account token (secret header)')
    ap.add_argument('--base', default=DEFAULT_BASE, help='backend base URL')
    ap.add_argument('--uid', default=None, help='filter request_logs by uid (default: token account)')
    ap.add_argument('--json', action='store_true', help='print machine-readable JSON')
    ap.add_argument('--all-rooms', action='store_true', help='include empty elevator/corridor slots')
    args = ap.parse_args()

    before_id = latest_log_id()
    data = api('/account/syncData', args.token, args.base)
    user = data.get('user') or {}
    status = user.get('status') or {}
    uid = args.uid or status.get('uid')
    paths = recent_paths(uid, before_id=before_id)
    summary = summarize(user, paths, include_all=args.all_rooms)

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    a = summary['account']
    print('== 推测页面 ==')
    print(summary['page'])
    if summary['recentPaths']:
        print('最近请求: ' + '  '.join(summary['recentPaths'][:6]))
    print()
    print('== 账号 ==')
    print(f"uid={a['uid']}  昵称={a['nickname']}  等级={a['level']}  理智={a['ap']}/{a['maxAp']}  主线={a['mainStageProgress']}")
    print(f"干员: 拥有 {summary['operators']['owned']} / 已进驻 {summary['operators']['assigned']}")
    print()
    print('== 基建 ==')
    for room in summary['building']:
        names = ', '.join(m['charId'] or str(m['instId']) for m in room['members']) or '-'
        print(f"{room['slotId']:>8}  {room['roomName']:<6} L{room['level']}  state={room['state']}  {names}")
    return 0


if __name__ == '__main__':
    sys.exit(main())

