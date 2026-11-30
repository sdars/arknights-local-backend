#!/usr/bin/env python3
"""Rebuild the new-account building layout from the fully unlocked lab account.

The original capture only contained the three starter slots (control room and
two elevators).  New accounts then had no manufacture/trading/meeting rooms,
so every building feature appeared broken on a fresh login.  This script copies
the validated 51-slot lab layout and resets all mutable runtime state.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "backend/data/arknights.sqlite3"
TEMPLATE_PATH = ROOT / "backend/data/player_template.json"
SOURCE_UID = "10000000"


def load_source_building() -> dict:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT user_json FROM accounts WHERE uid=?", (SOURCE_UID,)
    ).fetchone()
    conn.close()
    if not row:
        raise SystemExit(f"source account {SOURCE_UID} not found")
    return json.loads(row["user_json"])["building"]


def default_diy() -> dict:
    return {"wallPaper": None, "floor": None, "carpet": [], "other": []}


def default_trading_order(inst_id: int) -> dict:
    return {
        "instId": int(inst_id),
        "delivery": [{"id": "3003", "type": "MATERIAL", "count": 2}],
        "type": "O_GOLD",
        "gain": {"id": "4001", "type": "GOLD", "count": 1000},
        "buff": [],
    }


def reset_room(room_type: str, slot: dict, source: dict, now: int) -> dict:
    if room_type in ("ELEVATOR", "CORRIDOR"):
        return {}
    node = copy.deepcopy(source) if isinstance(source, dict) else {}
    node["presetQueue"] = []
    node["lastUpdateTime"] = now
    node["completeWorkTime"] = -1
    node["state"] = 0
    node.pop("statistic", None)
    if room_type == "CONTROL":
        node["apCost"] = -100
    elif room_type == "MANUFACTURE":
        node.update(
            {
                "formulaId": "1",
                "remainSolutionCnt": 0,
                "outputSolutionCnt": 0,
                "saveTime": 0,
                "tailTime": 0,
                "processPoint": 0,
                "apCost": -100,
                "display": {"base": -100, "buff": 0},
            }
        )
    elif room_type == "TRADING":
        limit = max(1, int(node.get("stockLimit") or 6))
        node.update(
            {
                "strategy": "O_GOLD",
                "stockLimit": limit,
                "apCost": 0,
                "stock": [default_trading_order(i) for i in range(1, limit + 1)],
            }
        )
    elif room_type == "DORMITORY":
        node["comfort"] = 5000
        node["diySolution"] = default_diy()
        node["lockQueue"] = [0, 0, 0, 0, 0]
    elif room_type == "PRIVATE":
        node["owners"] = []
        node["comfort"] = 0
        node["diySolution"] = default_diy()
    elif room_type == "WORKSHOP":
        node["statistic"] = {"noAddition": 0}
    elif room_type == "MEETING":
        node.update(
            {
                "state": 0,
                "ownStock": [],
                "receiveStock": [],
                "board": {},
                "dailyReward": None,
                "expiredReward": 0,
                "received": 0,
                "infoShare": {"ts": 0, "reward": 0},
                "mfc": {},
                "clueProduceTs": 0,
                "clueExchangeReady": False,
                "clueExchangeStartedTs": 0,
                "clueExchangeReward": 0,
                "socialReward": {"daily": 0, "search": 0},
                "startApCounter": {},
                "mustgetClue": [],
                "processPoint": 0,
                "messageLeave": {
                    "inUse": True,
                    "lastVisitTs": 0,
                    "lastShowTs": 0,
                    "lastUpdateSpTs": now,
                    "sp": {
                        "lastWeek": 0,
                        "lastWeekSum": 0,
                        "thisWeek": 0,
                        "thisWeekSum": 0,
                    },
                },
            }
        )
    elif room_type == "HIRE":
        node.update(
            {
                "state": 0,
                "refreshCount": 3,
                "processPoint": 0,
                "speed": 100,
            }
        )
    elif room_type == "TRAINING":
        node["trainee"] = {
            "charInstId": -1,
            "state": 0,
            "targetSkill": -1,
            "processPoint": 0,
            "speed": 1.0,
        }
        node["trainer"] = {"charInstId": -1, "state": 0}
    return node


def build_layout(source_building: dict, template_building: dict, now: int) -> None:
    source_slots = source_building["roomSlots"]
    slots = {}
    rooms: dict[str, dict] = {}
    for slot_id, raw_slot in source_slots.items():
        slot = copy.deepcopy(raw_slot)
        slot["charInstIds"] = [-1] * len(slot.get("charInstIds") or [])
        slot["state"] = 2
        slot["completeConstructTime"] = -1
        slots[slot_id] = slot
        room_type = str(slot.get("roomId") or "")
        rooms.setdefault(room_type, {})[slot_id] = reset_room(
            room_type,
            slot,
            source_building.get("rooms", {}).get(room_type, {}).get(slot_id, {}),
            now,
        )
    template_building["roomSlots"] = slots
    template_building["rooms"] = rooms
    template_building["assist"] = [-1, -1, -1, -1, -1]
    template_building["status"] = {
        "labor": {
            "value": 235,
            "maxValue": 235,
            "buffSpeed": 0,
            "processPoint": 0,
            "lastUpdateTime": now,
        },
        "workshop": {"bonusActive": 0, "bonus": {}},
    }
    for char in template_building.get("chars", {}).values():
        if isinstance(char, dict):
            char.update({"roomSlotId": "", "index": -1, "changeScale": 0})


def main() -> None:
    source = load_source_building()
    template = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
    user = template.get("user", template)
    build_layout(source, user["building"], int(time.time()))
    TEMPLATE_PATH.write_text(
        json.dumps(template, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(
        "updated",
        TEMPLATE_PATH,
        "rooms",
        len(user["building"]["rooms"]),
        "slots",
        len(user["building"]["roomSlots"]),
    )


if __name__ == "__main__":
    main()
