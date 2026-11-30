"""Explicit building service operations for every ServiceCode route.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request

from .. import game_data
from .. import social as social_service
from ..feature_common import (
    FeatureCall,
    as_dict,
    as_int,
    as_list,
    auth_error,
    body_id,
    call,
    ensure_dict,
    ensure_list,
    fail,
    finish,
    first_value,
)
from ..services import account_by_uid, player_data, save_player
from ..db import now_ts

router = APIRouter()

SHANGHAI = timezone(timedelta(hours=8))
CLUE_FACTIONS = ("RHINE", "PENGUIN", "BLACKSTEEL", "URSUS", "GLASGOW", "KJERAG", "RHODES")


def _building(call_obj: FeatureCall) -> dict:
    return ensure_dict(call_obj.user, "building")


def _building_table() -> dict:
    return game_data.excel("building_data.json") or {}


def _room_def(room_id: str) -> dict:
    return as_dict(as_dict(_building_table().get("rooms")).get(str(room_id or "")))


def _layout() -> dict:
    layouts = as_dict(_building_table().get("layouts"))
    return as_dict(layouts.get("v0") or next(iter(layouts.values()), {}))


def _phase(room_id: str, level: int) -> dict:
    phases = as_list(_room_def(room_id).get("phases"))
    index = max(0, min(level, len(phases)) - 1)
    return as_dict(phases[index]) if phases else {}


def _slot(building: dict, slot_id: str) -> dict | None:
    node = as_dict(building.get("roomSlots")).get(str(slot_id or ""))
    return node if isinstance(node, dict) else None


def _room_node(building: dict, slot_id: str, create: bool = False) -> dict | None:
    slot = _slot(building, slot_id)
    if not slot:
        return None
    room_id = str(slot.get("roomId") or "")
    if not room_id or room_id == "NONE":
        return None
    rooms = ensure_dict(building, "rooms")
    bucket = ensure_dict(rooms, room_id)
    node = bucket.get(str(slot_id))
    if not isinstance(node, dict) and create:
        node = _default_room_node(room_id, max(1, as_int(slot.get("level"), 1)))
        bucket[str(slot_id)] = node
    return node if isinstance(node, dict) else None


def _meeting_node(building: dict, create: bool = False) -> tuple[str, dict] | tuple[None, None]:
    rooms = as_dict(building.get("rooms"))
    meeting = as_dict(rooms.get("MEETING"))
    for slot_id, node in meeting.items():
        if isinstance(node, dict):
            return str(slot_id), node
    for slot_id, slot in as_dict(building.get("roomSlots")).items():
        if isinstance(slot, dict) and str(slot.get("roomId") or "") == "MEETING":
            if create:
                node = _default_room_node("MEETING", max(1, as_int(slot.get("level"), 1)))
                ensure_dict(rooms, "MEETING")[str(slot_id)] = node
                return str(slot_id), node
            return None, None
    return None, None


def _inventory(call_obj: FeatureCall) -> dict:
    return ensure_dict(call_obj.user, "inventory")


def _status(call_obj: FeatureCall) -> dict:
    return ensure_dict(call_obj.user, "status")


def _labor(call_obj: FeatureCall) -> dict:
    building = _building(call_obj)
    status = ensure_dict(building, "status")
    labor = ensure_dict(status, "labor")
    labor.setdefault("value", 0)
    labor.setdefault("maxValue", 0)
    labor.setdefault("buffSpeed", 0)
    labor.setdefault("processPoint", 0)
    labor.setdefault("lastUpdateTime", now_ts())
    return labor


def _bundle(item_id: str, count: int, item_type: str = "MATERIAL") -> dict:
    return {"id": str(item_id), "type": str(item_type), "count": max(0, int(count))}


def _take_bundles(call_obj: FeatureCall, costs: list[dict], factor: int = 1) -> str | None:
    inventory = _inventory(call_obj)
    status = _status(call_obj)
    needed: dict[tuple[str, str], int] = {}
    for raw in costs:
        cost = as_dict(raw)
        item_id = str(cost.get("id") or "")
        count = as_int(cost.get("count"), 0) * factor
        item_type = str(cost.get("type") or "MATERIAL")
        if not item_id or count <= 0:
            continue
        needed[(item_type, item_id)] = needed.get((item_type, item_id), 0) + count
    for (item_type, item_id), count in needed.items():
        if item_type == "GOLD":
            have = as_int(status.get("gold"), 0)
            label = "gold"
        else:
            have = as_int(inventory.get(item_id), 0)
            label = item_id
        if have < count:
            return f"not enough {label}: need {count}, have {have}"
    for (item_type, item_id), count in needed.items():
        if item_type == "GOLD":
            status["gold"] = as_int(status.get("gold"), 0) - count
        else:
            inventory[item_id] = as_int(inventory.get(item_id), 0) - count
    if needed:
        call_obj.touch("inventory", "status")
    return None


def _take_labor(call_obj: FeatureCall, amount: int) -> str | None:
    labor = _labor(call_obj)
    amount = max(0, int(amount))
    have = as_int(labor.get("value"), 0)
    if have < amount:
        return f"not enough labor: need {amount}, have {have}"
    labor["value"] = have - amount
    labor["lastUpdateTime"] = now_ts()
    call_obj.touch("building")
    return None


def _grant(call_obj: FeatureCall, bundles: list[dict], source: str) -> list[dict]:
    from ..feature_common import apply_items

    return apply_items(call_obj, bundles, source)


def _upgrade_phase_cost(call_obj: FeatureCall, room_id: str, target_level: int) -> str | None:
    phase = _phase(room_id, target_level)
    cost = as_dict(phase.get("buildCost"))
    error = _take_bundles(call_obj, as_list(cost.get("items")))
    if error:
        return error
    error = _take_labor(call_obj, as_int(cost.get("labor"), 0))
    if error:
        return error
    return None


def _trading_order(inst_id: int) -> dict:
    return {
        "instId": int(inst_id),
        "delivery": [_bundle("3003", 2)],
        "type": "O_GOLD",
        "gain": _bundle("4001", 1000, "GOLD"),
        "buff": [],
    }


def _trading_buff() -> dict:
    return {
        "speed": 0.31,
        "limit": 0,
        "apCost": {"all": 0, "single": {}, "self": {}},
        "rate": {},
        "tgw": [],
        "point": {},
        "manuLines": {},
        "orderWtBuff": [],
        "orderBuff": [],
        "violatedInfo": {"orderChecker": [], "cntBuff": []},
        "speGoldOrder": {"activated": False},
    }


def _manufacture_buff() -> dict:
    return {
        "apCost": {"self": {}, "all": 0},
        "speed": 0,
        "capacity": 0,
        "sSpeed": 0,
        "tSpeed": {},
        "cSpeed": 0,
        "capFrom": {},
        "maxSpeed": -1,
        "point": {},
        "flag": {},
        "skillExtend": {},
    }


def _default_diy() -> dict:
    return {"wallPaper": None, "floor": None, "carpet": [], "other": []}


def _default_room_node(room_type: str, level: int) -> dict:
    now = now_ts()
    node: dict = {"state": 0, "presetQueue": [], "lastUpdateTime": now, "completeWorkTime": -1}
    table = _building_table()
    if room_type == "MANUFACTURE":
        phases = as_list(as_dict(table.get("manufactData")).get("phases"))
        phase = as_dict(phases[max(0, min(level, len(phases)) - 1)]) if phases else {}
        node.update({
            "formulaId": "1",
            "remainSolutionCnt": 0,
            "outputSolutionCnt": 0,
            "saveTime": 0,
            "tailTime": 0,
            "capacity": as_int(phase.get("outputCapacity"), 24),
            "processPoint": 0,
            "apCost": -100,
            "buff": _manufacture_buff(),
            "display": {"base": -100, "buff": 0},
        })
    elif room_type == "TRADING":
        phases = as_list(as_dict(table.get("tradingData")).get("phases"))
        phase = as_dict(phases[max(0, min(level, len(phases)) - 1)]) if phases else {}
        limit = max(1, as_int(phase.get("orderLimit"), 6))
        node.update({
            "strategy": "O_GOLD",
            "stockLimit": limit,
            "apCost": 0,
            "stock": [_trading_order(i) for i in range(1, limit + 1)],
            "buff": _trading_buff(),
        })
    elif room_type == "POWER":
        node["buff"] = {
            "global": {"roomCnt": {}},
            "manufacture": {"charSpeed": {}},
            "laborSpeed": 0,
            "apCost": {"self": {}},
        }
    elif room_type == "DORMITORY":
        node.update({
            "buff": {"apCost": {"all": 0, "single": {"target": None, "value": 0}, "self": {}, "exclude": {}}, "point": {}},
            "diySolution": _default_diy(),
            "comfort": 0,
            "lockQueue": [0, 0, 0, 0, 0],
        })
    elif room_type == "PRIVATE":
        node.update({"owners": [], "comfort": 0, "diySolution": _default_diy()})
    elif room_type == "TRAINING":
        node.update({
            "buff": {
                "speed": 0.15,
                "lvEx": {},
                "lvCost": {},
                "apCost": -100,
                "reduce": {"target": None, "progress": 0, "cut": 1},
                "reduceTimeBd": {"fulltime": False, "activated": False, "cnt": 0, "reset": False},
            },
            "trainee": {"charInstId": -1, "state": 0, "targetSkill": -1, "processPoint": 0, "speed": 1.0},
            "trainer": {"charInstId": -1, "state": 0},
        })
    elif room_type == "MEETING":
        node.update({
            "buff": {"speed": 0, "weight": {faction: 0 for faction in CLUE_FACTIONS}, "flag": {}, "apCost": {"self": {}}, "notOwned": 0, "owned": 0},
            "startApCounter": {},
            "mustgetClue": [],
            "state": 1,
            "speed": 115,
            "processPoint": 0,
            "ownStock": [],
            "receiveStock": [],
            "board": {},
            "socialReward": {"daily": 0, "search": 0},
            "dailyReward": None,
            "expiredReward": 0,
            "received": 0,
            "infoShare": {"ts": 0, "reward": 0},
            "mfc": {},
            "messageLeave": {"inUse": True, "lastVisitTs": 0, "lastShowTs": 0, "lastUpdateSpTs": now, "sp": {"lastWeek": 0, "lastWeekSum": 0, "thisWeek": 0, "thisWeekSum": 0}},
            "diySolution": _default_diy(),
        })
    elif room_type == "HIRE":
        node.update({
            "buff": {"speed": 0.45, "point": {}, "apCost": {"self": {}}, "meeting": {"speedUp": 0}, "stack": {"clueWeight": {}, "char": []}},
            "state": 1,
            "refreshCount": 3 if level >= 3 else (2 if level >= 2 else 1),
            "processPoint": 0,
            "speed": 100 + max(0, level - 1) * 15,
        })
    elif room_type == "WORKSHOP":
        node["buff"] = {"rate": {}, "apRate": {}, "frate": [], "goldFree": {}}
    elif room_type == "RECYCLE":
        phases = as_list(as_dict(table.get("recycleData")).get("phases"))
        phase = as_dict(phases[max(0, min(level, len(phases)) - 1)]) if phases else {}
        node.update({
            "buff": {"speed": 0.0, "boostSpeed": 0.5},
            "productList": [],
            "capacity": as_int(phase.get("recycleCapacity"), 5),
            "curPoint": 0,
            "totalPoint": 0,
            "boostRemainTime": 0,
            "speed": as_int(phase.get("recycleSpeed"), 1),
            "poolId": "itemPool1",
            "display": {"base": 0, "buff": 0},
        })
    return node


def _day_start(ts: int | None = None) -> int:
    current = datetime.fromtimestamp(as_int(ts, now_ts()), SHANGHAI)
    reset = current.replace(hour=4, minute=0, second=0, microsecond=0)
    if current < reset:
        reset -= timedelta(days=1)
    return int(reset.timestamp())


def _week_start(ts: int | None = None) -> int:
    current = datetime.fromtimestamp(as_int(ts, now_ts()), SHANGHAI)
    reset = current.replace(hour=4, minute=0, second=0, microsecond=0)
    if current < reset:
        reset -= timedelta(days=1)
    reset -= timedelta(days=reset.weekday())
    return int(reset.timestamp())


def _clue_chars(user: dict) -> list[dict]:
    chars = as_dict(as_dict(user.get("troop")).get("chars"))
    result = []
    for char in list(chars.values())[:2]:
        if not isinstance(char, dict):
            continue
        result.append({
            "charId": str(char.get("charId") or ""),
            "level": as_int(char.get("level"), 1),
            "evolvePhase": as_int(char.get("evolvePhase"), 0),
            "skin": str(char.get("skin") or ""),
        })
    return result


def _make_clue(call_obj: FeatureCall, faction: str | None = None, seq: int | None = None) -> dict:
    status = _status(call_obj)
    uid = str(status.get("uid") or call_obj.account.get("uid") or "0")
    now = now_ts()
    chosen = faction or random.choice(CLUE_FACTIONS[:-1])
    serial = seq if seq is not None else random.randint(1, 7)
    return {
        "id": f"{uid}#{serial}#{now}",
        "type": chosen,
        "number": serial,
        "uid": as_int(uid, 0),
        "name": str(status.get("nickName") or "博士"),
        "nickNum": str(status.get("nickNumber") or "0"),
        "chars": _clue_chars(call_obj.user),
        "inUse": 0,
        "ts": now,
    }


def _board_factions(node: dict) -> list[str]:
    board = node.get("board")
    return list(board.keys()) if isinstance(board, dict) and board else []


def _deleted_board(call_obj: FeatureCall, slot_id: str, factions: list[str]) -> None:
    if not factions:
        return
    deleted = call_obj.delta.setdefault("deleted", {})
    building = deleted.setdefault("building", {})
    rooms = building.setdefault("rooms", {})
    meeting = rooms.setdefault("MEETING", {})
    meeting.setdefault(slot_id, {})["board"] = list(factions)


def _clue_result(call_obj: FeatureCall, **extra) -> dict:
    call_obj.extra.update(extra)
    return finish(call_obj, "building", "status", "inventory")


def _ensure_daily_clue(call_obj: FeatureCall, node: dict) -> None:
    today = _day_start()
    produced = as_int(node.get("clueProduceTs"), 0)
    pending = node.get("dailyReward")
    if produced >= today and (isinstance(pending, dict) or produced):
        return
    node["clueProduceTs"] = today
    missing = [faction for faction in CLUE_FACTIONS[:-1] if faction not in _board_factions(node)]
    faction = random.choice(missing or list(CLUE_FACTIONS[:-1]))
    node["dailyReward"] = _make_clue(call_obj, faction)
    call_obj.touch("building")


def _visitor_rows(user: dict) -> list[dict]:
    building = as_dict(user.get("building"))
    raw = building.get("recentVisitors")
    if not isinstance(raw, list):
        raw = building.get("visitors")
    rows = []
    for entry in as_list(raw):
        if not isinstance(entry, dict) or not entry.get("uid"):
            continue
        rows.append({
            "uid": str(entry.get("uid")),
            "nickName": str(entry.get("nickName") or "博士"),
            "nickNumber": str(entry.get("nickNumber") or "0"),
            "secretary": str(entry.get("secretary") or ""),
            "secretarySkinId": str(entry.get("secretarySkinId") or ""),
            "secretarySkinSp": bool(entry.get("secretarySkinSp")),
            "avatar": as_dict(entry.get("avatar")),
            "level": as_int(entry.get("level"), 1),
            "ts": as_int(entry.get("ts"), 0),
            "visitCount": as_int(entry.get("visitCount"), 1),
        })
    return rows


def _message_board_visitors(user: dict) -> dict:
    week_start = _week_start()
    last_week_start = week_start - 7 * 86400
    day_start = _day_start()
    grouped: dict[str, dict] = {}
    for row in _visitor_rows(user):
        ts = as_int(row.get("ts"), 0)
        if ts < last_week_start:
            continue
        uid = row["uid"]
        if uid in grouped:
            grouped[uid]["visitCount"] += max(1, as_int(row.get("visitCount"), 1))
            grouped[uid]["lastVisitTs"] = max(grouped[uid]["lastVisitTs"], ts)
            continue
        grouped[uid] = {
            "uid": uid,
            "nickName": row["nickName"],
            "nickNumber": row["nickNumber"],
            "avatar": row["avatar"],
            "secretarySkinId": row["secretarySkinId"],
            "secretary": row["secretary"],
            "secretarySkinSp": row["secretarySkinSp"],
            "level": row["level"],
            "lastVisitTs": ts,
            "nameCardSkin": "nc_rhodes_default",
            "nameCardSkinTmpl": 0,
            "visitCount": max(1, as_int(row.get("visitCount"), 1)),
            "infoShare": 0,
            "recentVisited": ts >= day_start,
            "emoji": "building_basic_04",
        }
    this_week = []
    last_week = []
    today = 0
    weekly = 0
    previous = 0
    for item in grouped.values():
        if as_int(item.get("lastVisitTs"), 0) >= week_start:
            this_week.append(item)
            weekly += as_int(item.get("visitCount"), 1)
            if as_int(item.get("lastVisitTs"), 0) >= day_start:
                today += 1
        else:
            last_week.append(item)
            previous += as_int(item.get("visitCount"), 1)
    this_week.sort(key=lambda item: as_int(item.get("lastVisitTs"), 0), reverse=True)
    last_week.sort(key=lambda item: as_int(item.get("lastVisitTs"), 0), reverse=True)
    return {
        "thisWeekVisitors": this_week,
        "lastWeekVisitors": last_week,
        "todayVisit": today,
        "weeklyVisit": weekly,
        "lastWeekVisit": previous,
        "lastWeekSpReward": 0,
    }


@router.post("/building/cleanRoomSlot")
async def building_clean_room_slot(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    layout = _layout()
    slot_def = as_dict(as_dict(layout.get("slots")).get(slot_id))
    if not slot_def:
        return fail(f"unknown roomSlotId: {slot_id}")
    building = _building(call_obj)
    slots = ensure_dict(building, "roomSlots")
    if slot_id in slots:
        return fail(f"roomSlot already cleaned: {slot_id}")
    clean_id = str(slot_def.get("cleanCostId") or "")
    ordered = sorted(
        [sid for sid, item in as_dict(layout.get("slots")).items() if str(as_dict(item).get("cleanCostId") or "") == clean_id],
        key=lambda value: (as_int(value.rsplit("_", 1)[-1], 10**9), value),
    )
    index = ordered.index(slot_id) if slot_id in ordered else 0
    number = as_dict(as_dict(as_dict(layout.get("cleanCosts")).get(clean_id)).get("number"))
    clean = as_dict(number.get(str(index)) or number.get("0"))
    error = _take_bundles(call_obj, as_list(clean.get("items")))
    if error:
        return fail(error)
    error = _take_labor(call_obj, as_int(slot_def.get("costLabor"), 0))
    if error:
        return fail(error)
    labor = _labor(call_obj)
    labor["maxValue"] = as_int(labor.get("maxValue"), 0) + as_int(slot_def.get("provideLabor"), 0)
    labor["value"] = min(as_int(labor.get("maxValue"), 0), as_int(labor.get("value"), 0) + as_int(slot_def.get("provideLabor"), 0))
    category = str(slot_def.get("category") or "")
    auto = {"ELEVATOR": "ELEVATOR", "CORRIDOR": "CORRIDOR", "SPECIAL": "CONTROL", "CUSTOM": "DORMITORY", "CUSTOM_P": "PRIVATE"}.get(category)
    new_slot = {
        "level": 1 if auto else 0,
        "state": 2 if auto else 0,
        "roomId": auto or "NONE",
        "charInstIds": [],
        "completeConstructTime": -1,
    }
    slots[slot_id] = new_slot
    if auto:
        ensure_dict(ensure_dict(building, "rooms"), auto)[slot_id] = _default_room_node(auto, 1)
    call_obj.touch("building", "inventory")
    return finish(call_obj, "building", "inventory")


@router.post("/building/buildRoom")
async def building_build_room(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    room_id = body_id(call_obj.body, "roomId")
    building = _building(call_obj)
    slot = _slot(building, slot_id)
    if not slot:
        return fail(f"roomSlot not cleaned yet: {slot_id}")
    if as_int(slot.get("state"), 0) != 0:
        return fail(f"roomSlot is not empty: {slot_id}")
    room = _room_def(room_id)
    if not room:
        return fail(f"unknown roomId: {room_id}")
    layout_slot = as_dict(as_dict(_layout().get("slots")).get(slot_id))
    if str(layout_slot.get("category") or "") != str(room.get("category") or ""):
        return fail(f"roomId {room_id} cannot be built in slot {slot_id}")
    existing = len(as_dict(as_dict(building.get("rooms")).get(room_id)))
    max_count = as_int(room.get("maxCount"), -1)
    if max_count >= 0 and existing >= max_count:
        return fail(f"room count limit reached: {room_id} max={max_count}")
    phase = _phase(room_id, 1)
    cost = as_dict(phase.get("buildCost"))
    error = _take_bundles(call_obj, as_list(cost.get("items")))
    if error:
        return fail(error)
    error = _take_labor(call_obj, as_int(cost.get("labor"), 0))
    if error:
        return fail(error)
    build_time = as_int(cost.get("time"), 0)
    slot.update({
        "level": 0 if build_time > 0 else 1,
        "state": 1 if build_time > 0 else 2,
        "roomId": room_id,
        "completeConstructTime": now_ts() + build_time if build_time > 0 else -1,
    })
    slot.setdefault("charInstIds", [])
    node = _default_room_node(room_id, 1)
    ensure_dict(ensure_dict(building, "rooms"), room_id)[slot_id] = node
    if room_id == "MEETING":
        _ensure_daily_clue(call_obj, node)
    call_obj.touch("building", "inventory")
    call_obj.extra["alert"] = []
    return finish(call_obj, "building", "inventory")


@router.post("/building/upgradeRoom")
async def building_upgrade_room(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    slot = _slot(_building(call_obj), slot_id)
    if not slot:
        return fail(f"unknown room slot: {slot_id}")
    if as_int(slot.get("state"), 0) != 2:
        return fail(f"room is not idle: {slot_id}")
    room_id = str(slot.get("roomId") or "")
    current = max(1, as_int(slot.get("level"), 1))
    target = as_int(call_obj.body.get("targetLevel"), current + 1)
    if target <= current or target > len(as_list(_room_def(room_id).get("phases"))):
        return fail(f"invalid target level: {target} (current {current})")
    error = _upgrade_phase_cost(call_obj, room_id, target)
    if error:
        return fail(error)
    build_time = as_int(as_dict(_phase(room_id, target).get("buildCost")).get("time"), 0)
    slot["targetLevel"] = target
    slot["state"] = 1
    slot["completeConstructTime"] = now_ts() + max(1, build_time)
    call_obj.touch("building", "inventory")
    return finish(call_obj, "building", "inventory")


@router.post("/building/completeUpgradeRoom")
async def building_complete_upgrade_room(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    slot = _slot(_building(call_obj), slot_id)
    if not slot:
        return fail(f"unknown room slot: {slot_id}")
    if as_int(slot.get("state"), 0) != 1:
        return fail(f"room is not upgrading: {slot_id}")
    target = as_int(call_obj.body.get("targetLevel"), as_int(slot.get("targetLevel"), as_int(slot.get("level"), 1) + 1))
    slot["level"] = max(1, target)
    slot["state"] = 2
    slot["completeConstructTime"] = -1
    slot.pop("targetLevel", None)
    node = _room_node(_building(call_obj), slot_id, create=True)
    if node is not None:
        node["lastUpdateTime"] = now_ts()
    call_obj.touch("building")
    call_obj.extra["alert"] = []
    return finish(call_obj, "building")


@router.post("/building/degradeRoom")
async def building_degrade_room(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    slot = _slot(_building(call_obj), slot_id)
    if not slot:
        return fail(f"unknown room slot: {slot_id}")
    room_id = str(slot.get("roomId") or "")
    current = max(1, as_int(slot.get("level"), 1))
    target = as_int(call_obj.body.get("targetLevel"), current - 1)
    if target <= 0 or target >= current:
        return fail(f"invalid target level: {target} (current {current})")
    payback: dict[str, int] = {}
    for level in range(target + 1, current + 1):
        for raw in as_list(as_dict(_phase(room_id, level).get("buildCost")).get("items")):
            item = as_dict(raw)
            item_id = str(item.get("id") or "")
            count = as_int(item.get("count"), 0)
            if item_id and count:
                payback[item_id] = payback.get(item_id, 0) + count
    if payback:
        _grant(call_obj, [_bundle(item_id, count) for item_id, count in payback.items()], "building_degrade")
    slot["level"] = target
    slot["state"] = 2
    slot.pop("targetLevel", None)
    ensure_dict(ensure_dict(_building(call_obj), "rooms"), room_id)[slot_id] = _default_room_node(room_id, target)
    call_obj.touch("building")
    call_obj.extra["payback"] = [
        {"id": item_id, "type": "MATERIAL", "count": count} for item_id, count in payback.items()
    ]
    return finish(call_obj, "building", "inventory")


def _assign_chars(call_obj: FeatureCall, slot_id: str, raw_ids: list) -> str | None:
    building = _building(call_obj)
    slot = _slot(building, slot_id)
    if not slot:
        return f"unknown room slot: {slot_id}"
    if as_int(slot.get("state"), 0) != 2:
        return f"room is not built: {slot_id}"
    room_id = str(slot.get("roomId") or "")
    level = max(1, as_int(slot.get("level"), 1))
    capacity = as_int(_phase(room_id, level).get("maxStationedNum"), 0)
    wanted = []
    for raw in raw_ids:
        inst_id = as_int(raw, -1)
        if inst_id > 0 and inst_id not in wanted:
            wanted.append(inst_id)
    if capacity > 0 and len(wanted) > capacity:
        return f"too many chars: {len(wanted)} > {capacity}"
    troop_chars = as_dict(as_dict(call_obj.user.get("troop")).get("chars"))
    building_chars = ensure_dict(building, "chars")
    for inst_id in wanted:
        if str(inst_id) not in troop_chars and str(inst_id) not in building_chars:
            return f"unknown charInstId: {inst_id}"
    wanted_set = set(wanted)
    for other_id, other in as_dict(building.get("roomSlots")).items():
        if str(other_id) == slot_id or not isinstance(other, dict):
            continue
        ids = as_list(other.get("charInstIds"))
        changed = False
        for index, inst_id in enumerate(ids):
            if as_int(inst_id, -1) in wanted_set:
                ids[index] = -1
                changed = True
        if changed:
            other["charInstIds"] = ids
            if str(other.get("roomId") or "") == "TRAINING":
                node = _room_node(building, str(other_id))
                if node is not None:
                    for key in ("trainee", "trainer"):
                        person = ensure_dict(node, key)
                        if as_int(person.get("charInstId"), -1) in wanted_set:
                            person["charInstId"] = -1
                            person["state"] = 0
    for inst_id in as_list(slot.get("charInstIds")):
        old = as_int(inst_id, -1)
        if old <= 0 or old in wanted_set:
            continue
        char = building_chars.get(str(old))
        if isinstance(char, dict):
            char.update({"roomSlotId": "", "index": -1, "changeScale": 0})
    now = now_ts()
    for index, inst_id in enumerate(wanted):
        key = str(inst_id)
        char = building_chars.get(key)
        if not isinstance(char, dict):
            troop = as_dict(troop_chars.get(key))
            char = {
                "charId": str(troop.get("charId") or ""),
                "lastApAddTime": now,
                "ap": 8640000,
                "roomSlotId": "",
                "index": -1,
                "changeScale": 0,
                "bubble": {"normal": {"add": -1, "ts": 0}, "assist": {"add": -1, "ts": 0}, "private": {"add": -1, "ts": 0}},
                "workTime": 0,
                "privateRooms": [],
            }
            building_chars[key] = char
        char.update({"roomSlotId": slot_id, "index": index, "changeScale": 0})
        char.setdefault("lastApAddTime", now)
    total = capacity if capacity > 0 else len(wanted)
    slot["charInstIds"] = wanted[:total] + [-1] * max(0, total - len(wanted))
    if room_id == "TRAINING":
        node = _room_node(building, slot_id, create=True)
        if node is not None:
            trainee = ensure_dict(node, "trainee")
            trainer = ensure_dict(node, "trainer")
            trainer_id = wanted[0] if wanted else -1
            trainee_id = wanted[1] if len(wanted) > 1 else -1
            trainer.update({"charInstId": trainer_id, "state": 3 if trainer_id > 0 else 0})
            if as_int(trainee.get("state"), 0) != 1 or as_int(trainee.get("charInstId"), -1) != trainee_id:
                trainee.update({"charInstId": trainee_id, "state": 3 if trainee_id > 0 else 0, "targetSkill": -1, "processPoint": 0})
            node["lastUpdateTime"] = now
    call_obj.touch("building")
    return None


@router.post("/building/assignChar")
async def building_assign_char(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    ids = call_obj.body.get("charInstIdList")
    if not isinstance(ids, list):
        ids = call_obj.body.get("charInstIds")
    error = _assign_chars(call_obj, slot_id, as_list(ids))
    if error:
        return fail(error)
    return finish(call_obj, "building")


@router.post("/building/batchChangeWorkChar")
async def building_batch_change_work_char(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    entries = []
    raw = call_obj.body.get("workCharList")
    if isinstance(raw, list):
        entries = raw
    elif isinstance(call_obj.body.get("list"), list):
        entries = call_obj.body["list"]
    elif call_obj.body.get("roomSlotId"):
        entries = [call_obj.body]
    elif isinstance(call_obj.body.get("assigns"), dict):
        entries = [{"roomSlotId": key, "charInstIdList": value} for key, value in call_obj.body["assigns"].items()]
    if not entries:
        return fail("workCharList required")
    for entry in entries:
        item = as_dict(entry)
        slot_id = body_id(item, "roomSlotId", "slotId")
        ids = item.get("charInstIdList")
        if not isinstance(ids, list):
            ids = item.get("charInstIds")
        error = _assign_chars(call_obj, slot_id, as_list(ids))
        if error:
            return fail(error)
    return finish(call_obj, "building")


@router.post("/building/batchRestChar")
async def building_batch_rest_char(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    raw = call_obj.body.get("charInstIdList")
    if not isinstance(raw, list):
        raw = call_obj.body.get("charInstIds")
    selected = {as_int(value, -1) for value in as_list(raw) if as_int(value, -1) > 0}
    for slot in as_dict(building.get("roomSlots")).values():
        if not isinstance(slot, dict):
            continue
        ids = as_list(slot.get("charInstIds"))
        if selected:
            slot["charInstIds"] = [-1 if as_int(value, -1) in selected else value for value in ids]
        else:
            slot["charInstIds"] = [-1 for _value in ids]
    chars = as_dict(building.get("chars"))
    for inst_id, char in chars.items():
        if isinstance(char, dict) and (not selected or as_int(inst_id, -1) in selected):
            char.update({"roomSlotId": "", "index": -1, "changeScale": 0})
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/buyLabor")
async def building_buy_labor(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    cost_ap = max(1, as_int(call_obj.body.get("costAp"), 1))
    status = _status(call_obj)
    labor = _labor(call_obj)
    have_ap = as_int(status.get("ap"), 0)
    if have_ap < cost_ap:
        return fail(f"not enough ap: need {cost_ap}, have {have_ap}")
    have_labor = as_int(labor.get("value"), 0)
    max_labor = as_int(labor.get("maxValue"), 0)
    if have_labor >= max_labor:
        return fail(f"labor is full: {have_labor}/{max_labor}")
    status["ap"] = have_ap - cost_ap
    status["lastApAddTime"] = now_ts()
    labor["value"] = min(max_labor, have_labor + cost_ap)
    labor["lastUpdateTime"] = now_ts()
    call_obj.touch("status", "building")
    return finish(call_obj, "status", "building")


@router.post("/building/changeManufactureSolution")
async def building_change_manufacture_solution(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    building = _building(call_obj)
    node = _room_node(building, slot_id, create=True)
    slot = _slot(building, slot_id)
    if not node or not slot or str(slot.get("roomId") or "") != "MANUFACTURE":
        return fail(f"no MANUFACTURE room at {slot_id}")
    formula_id = body_id(call_obj.body, "targetFormulaId", "formulaId")
    formulas = as_dict(_building_table().get("manufactFormulas"))
    if formula_id not in formulas:
        return fail(f"unknown manufacture formula: {formula_id}")
    count = as_int(call_obj.body.get("solutionCount"), 0)
    if count <= 0:
        count = max(1, as_int(node.get("capacity"), 24))
    node.update({"formulaId": formula_id, "remainSolutionCnt": count, "state": 1, "lastUpdateTime": now_ts()})
    buff = node.get("buff")
    if not isinstance(buff, dict):
        buff = {}
        node["buff"] = buff
    # ``buff.speed`` is a bonus, not an absolute rate: -1 means -100% and the
    # client renders the line as 制造暂停中 with a 00:00:00 countdown even
    # though the plan was accepted.  Keep the neutral 0 bonus for a fresh
    # plan; operator skills layer their own bonus on top.
    buff["speed"] = 0.0
    call_obj.touch("building")
    call_obj.extra["change"] = True
    return finish(call_obj, "building")


@router.post("/building/changeSaleSolution")
async def building_change_sale_solution(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    building = _building(call_obj)
    slot = _slot(building, slot_id)
    node = _room_node(building, slot_id, create=True)
    if not slot or not node:
        return fail(f"unknown room slot: {slot_id}")
    room_id = str(slot.get("roomId") or "")
    target = body_id(call_obj.body, "targetFormulaId", "formulaId", "strategy")
    if room_id == "TRADING":
        if target not in ("O_GOLD", "O_DIAMOND", "O_ASC", "O_GOLD_EXTRA"):
            return fail(f"unknown trading strategy: {target}")
        node["strategy"] = target
    elif room_id == "SHOP":
        stock = ensure_list(node, "stock")
        index = as_int(call_obj.body.get("stockIndex"), 0)
        while len(stock) <= index:
            stock.append({})
        stock[index].update({"formulaId": target, "itemCnt": as_int(call_obj.body.get("solutionCount"), 1), "state": 1})
    else:
        return fail(f"room {slot_id} does not use sale formulas")
    call_obj.touch("building")
    call_obj.extra["change"] = True
    return finish(call_obj, "building")


@router.post("/building/changeStrategy")
async def building_change_strategy(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "slotId", "roomSlotId")
    building = _building(call_obj)
    node = _room_node(building, slot_id, create=True)
    if not node:
        return fail(f"unknown room slot: {slot_id}")
    strategy = body_id(call_obj.body, "strategy", "targetFormulaId")
    if not strategy:
        return fail("strategy required")
    node["strategy"] = strategy
    node["lastUpdateTime"] = now_ts()
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/deleteOrder")
async def building_delete_order(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "slotId", "roomSlotId")
    node = _room_node(_building(call_obj), slot_id, create=True)
    if not node:
        return fail(f"unknown room slot: {slot_id}")
    order_id = as_int(call_obj.body.get("orderId"), 0)
    stock = ensure_list(node, "stock")
    original = len(stock)
    stock[:] = [order for order in stock if not isinstance(order, dict) or as_int(order.get("instId"), -1) != order_id]
    if len(stock) == original:
        return fail(f"order not found: {order_id}")
    node["lastUpdateTime"] = now_ts()
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/accelerateOrder")
async def building_accelerate_order(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "slotId", "roomSlotId")
    node = _room_node(_building(call_obj), slot_id, create=True)
    if not node:
        return fail(f"unknown room slot: {slot_id}")
    cost = max(1, as_int(call_obj.body.get("cost"), 1))
    error = _take_labor(call_obj, cost)
    if error:
        return fail(error)
    now = now_ts()
    complete = as_int(node.get("completeWorkTime"), 0)
    if complete > 0:
        node["completeWorkTime"] = max(now, complete - cost * 180)
    next_order = as_dict(node.get("next"))
    if next_order:
        next_order["processPoint"] = max(0, as_int(next_order.get("processPoint"), 0) - cost * 180)
    node["lastUpdateTime"] = now
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/accelerateSolution")
async def building_accelerate_solution(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "slotId", "roomSlotId")
    node = _room_node(_building(call_obj), slot_id, create=True)
    if not node:
        return fail(f"unknown room slot: {slot_id}")
    cost = max(1, as_int(call_obj.body.get("cost"), 1))
    error = _take_labor(call_obj, cost)
    if error:
        return fail(error)
    now = now_ts()
    complete = as_int(node.get("completeWorkTime"), 0)
    if complete > 0:
        node["completeWorkTime"] = max(now, complete - cost * 180)
    if "processPoint" in node:
        node["processPoint"] = max(0, as_int(node.get("processPoint"), 0) - cost * 180)
    node["lastUpdateTime"] = now
    call_obj.touch("building")
    return finish(call_obj, "building")


def _advance_manufacture(node: dict, level: int, now: int) -> None:
    remain = as_int(node.get("remainSolutionCnt"), 0)
    if remain <= 0 or as_int(node.get("state"), 0) != 1:
        node["state"] = 0
        node["lastUpdateTime"] = now
        return
    last = as_int(node.get("lastUpdateTime"), now)
    elapsed = max(0, min(now - last, 12 * 3600))
    point = max(0.0, float(node.get("processPoint") or 0)) + elapsed
    formula_id = str(node.get("formulaId") or "1")
    formula = as_dict(as_dict(_building_table().get("manufactFormulas")).get(formula_id))
    cost_point = max(1.0, float(formula.get("costPoint") or 2700))
    made = min(remain, int(point // cost_point), max(0, as_int(node.get("capacity"), 24) - as_int(node.get("outputSolutionCnt"), 0)))
    if made > 0:
        node["outputSolutionCnt"] = as_int(node.get("outputSolutionCnt"), 0) + made
        node["remainSolutionCnt"] = remain - made
        point -= made * cost_point
    node["processPoint"] = round(point, 3)
    node["lastUpdateTime"] = now
    if as_int(node.get("remainSolutionCnt"), 0) <= 0:
        node["state"] = 0
    elif as_int(node.get("outputSolutionCnt"), 0) >= as_int(node.get("capacity"), 24):
        node["state"] = 0


def _deliver_trading_order(call_obj: FeatureCall, slot_id: str, node: dict, order: dict) -> tuple[list[dict], str | None]:
    delivery = as_list(order.get("delivery"))
    error = _take_bundles(call_obj, delivery)
    if error:
        return [], error
    gain = as_dict(order.get("gain"))
    gain_id = str(gain.get("id") or "")
    gain_type = str(gain.get("type") or "MATERIAL")
    count = as_int(gain.get("count"), 0)
    if not gain_id or count <= 0:
        return [], "order has no gain"
    granted = _grant(call_obj, [_bundle(gain_id, count, gain_type)], "building_trading")
    node["lastUpdateTime"] = now_ts()
    return granted, None


@router.post("/building/settleManufacture")
async def building_settle_manufacture(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    bucket = as_dict(as_dict(building.get("rooms")).get("MANUFACTURE"))
    if not bucket:
        return fail("no MANUFACTURE room")
    requested = call_obj.body.get("roomSlotIdList")
    target_ids = [str(value) for value in as_list(requested)] if isinstance(requested, list) and requested else list(bucket)
    now = now_ts()
    produced = []
    for slot_id in target_ids:
        node = bucket.get(slot_id)
        if not isinstance(node, dict):
            continue
        slot = _slot(building, slot_id)
        level = max(1, as_int(as_dict(slot).get("level"), 1))
        stationed = [value for value in as_list(as_dict(slot).get("charInstIds")) if as_int(value, -1) > 0]
        if stationed:
            _advance_manufacture(node, level, now)
        else:
            # No operators: the line is paused; keep the collected output.
            node["state"] = 0
            node["lastUpdateTime"] = now
        output = as_int(node.get("outputSolutionCnt"), 0)
        if output <= 0:
            continue
        node["outputSolutionCnt"] = 0
        formula = as_dict(as_dict(_building_table().get("manufactFormulas")).get(str(node.get("formulaId") or "1")))
        item_id = str(formula.get("itemId") or "")
        per = max(1, as_int(formula.get("count"), 1))
        if item_id:
            produced.append(_bundle(item_id, output * per))
    granted = _grant(call_obj, produced, "building_manufacture") if produced else []
    call_obj.extra["supplement"] = as_int(call_obj.body.get("supplement"), 0)
    call_obj.extra["items"] = granted
    call_obj.touch("building")
    return finish(call_obj, "building", "inventory")


@router.post("/building/deliveryOrder")
async def building_delivery_order(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "slotId", "roomSlotId")
    node = _room_node(_building(call_obj), slot_id, create=True)
    if not node:
        return fail(f"no TRADING room at {slot_id}")
    order_id = as_int(call_obj.body.get("orderId"), 0)
    stock = ensure_list(node, "stock")
    index = next((i for i, order in enumerate(stock) if isinstance(order, dict) and as_int(order.get("instId"), -1) == order_id), -1)
    if index < 0:
        return fail(f"order not found: {order_id}")
    order = stock[index]
    granted, error = _deliver_trading_order(call_obj, slot_id, node, order)
    if error:
        return fail(error)
    stock.pop(index)
    call_obj.touch("building")
    call_obj.extra["items"] = granted
    return finish(call_obj, "building", "inventory", "status")


@router.post("/building/deliveryBatchOrder")
async def building_delivery_batch_order(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    trading = as_dict(as_dict(building.get("rooms")).get("TRADING"))
    if not trading:
        return fail("no TRADING room")
    requested = call_obj.body.get("slotList")
    target_ids = [str(value) for value in as_list(requested)] if isinstance(requested, list) and requested else list(trading)
    delivered: dict[str, list[dict]] = {}
    for slot_id in target_ids:
        node = trading.get(slot_id)
        if not isinstance(node, dict):
            continue
        remain = []
        gains = []
        for order in as_list(node.get("stock")):
            if not isinstance(order, dict):
                continue
            granted, error = _deliver_trading_order(call_obj, slot_id, node, order)
            if error:
                remain.append(order)
                continue
            gains.extend(granted)
        node["stock"] = remain
        if gains:
            delivered[slot_id] = gains
    if not delivered:
        return fail("no deliverable trading orders")
    call_obj.extra["delivered"] = delivered
    call_obj.touch("building")
    return finish(call_obj, "building", "inventory", "status")


@router.post("/building/settleSale")
async def building_settle_sale(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    trading = as_dict(as_dict(building.get("rooms")).get("TRADING"))
    if not trading:
        return fail("no TRADING room")
    requested = call_obj.body.get("roomSlotIdList")
    target_ids = [str(value) for value in as_list(requested)] if isinstance(requested, list) and requested else list(trading)
    delivered: dict[str, list[dict]] = {}
    for slot_id in target_ids:
        node = trading.get(slot_id)
        if not isinstance(node, dict):
            continue
        remain = []
        gains = []
        for order in as_list(node.get("stock")):
            if not isinstance(order, dict):
                continue
            granted, error = _deliver_trading_order(call_obj, slot_id, node, order)
            if error:
                remain.append(order)
            else:
                gains.extend(granted)
        node["stock"] = remain
        node["lastUpdateTime"] = now_ts()
        if gains:
            delivered[slot_id] = gains
    call_obj.extra["delivered"] = delivered
    call_obj.touch("building")
    return finish(call_obj, "building", "inventory", "status")


@router.post("/building/settleRecycleRoom")
async def building_settle_recycle_room(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    recycle = as_dict(as_dict(building.get("rooms")).get("RECYCLE"))
    if not recycle:
        return fail("no RECYCLE room")
    requested = call_obj.body.get("roomSlotIdList")
    target_ids = [str(value) for value in as_list(requested)] if isinstance(requested, list) and requested else list(recycle)
    outputs: list[dict] = []
    for slot_id in target_ids:
        node = recycle.get(slot_id)
        if not isinstance(node, dict):
            continue
        outputs.extend(item for item in as_list(node.get("productList")) if isinstance(item, dict))
        node["productList"] = []
        node["state"] = 0
        node["completeWorkTime"] = -1
        node["boostRemainTime"] = 0
    if not outputs:
        return fail("no recycle products to settle")
    granted = _grant(call_obj, outputs, "building_recycle")
    call_obj.extra["rewards"] = granted
    call_obj.touch("building")
    return finish(call_obj, "building", "inventory")


@router.post("/building/boostRecycleRoom")
async def building_boost_recycle_room(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    node = _room_node(_building(call_obj), slot_id, create=True)
    if not node:
        return fail(f"no RECYCLE room at {slot_id}")
    costs = as_list(call_obj.body.get("costItemList")) or as_list(call_obj.body.get("costs"))
    if costs:
        error = _take_bundles(call_obj, costs)
        if error:
            return fail(error)
    table = _building_table()
    pool = as_dict(as_dict(table.get("recycleRoomOutputPoolContentDatas")).get("itemPool1"))
    candidates = [item for item in as_list(pool.get("items")) if isinstance(item, dict)]
    if not candidates:
        return fail("recycle output pool is unavailable")
    item = random.choices(candidates, weights=[max(1, as_int(entry.get("weight"), 1)) for entry in candidates], k=1)[0]
    bundle = _bundle(str(item.get("itemId") or ""), max(1, as_int(item.get("count"), 1)))
    node["productList"] = ensure_list(node, "productList")
    node["productList"].append(bundle)
    node["boostRemainTime"] = as_int(node.get("boostRemainTime"), 0) + 3600
    node["state"] = 0
    node["lastUpdateTime"] = now_ts()
    call_obj.touch("building")
    return finish(call_obj, "building", "inventory")


@router.post("/building/workshopSynthesis")
async def building_workshop_synthesis(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    formula_id = body_id(call_obj.body, "formulaId")
    times = max(1, as_int(call_obj.body.get("times"), 1))
    formula = as_dict(as_dict(_building_table().get("workshopFormulas")).get(formula_id))
    if not formula:
        return fail(f"unknown workshop formula: {formula_id}")
    costs = as_list(formula.get("costs"))
    gold_cost = as_int(formula.get("goldCost"), 0) * times
    if gold_cost:
        costs = [*costs, _bundle("4001", gold_cost, "GOLD")]
    error = _take_bundles(call_obj, costs)
    if error:
        return fail(error)
    item_id = str(formula.get("itemId") or "")
    out_count = max(1, as_int(formula.get("count"), 1)) * times
    main = _bundle(item_id, out_count)
    additional: list[dict] = []
    rate = float(formula.get("extraOutcomeRate") or 0)
    groups = [entry for entry in as_list(formula.get("extraOutcomeGroup")) if isinstance(entry, dict)]
    for _ in range(times):
        if not groups or random.random() >= rate:
            continue
        pick = random.choices(groups, weights=[max(1, as_int(entry.get("weight"), 1)) for entry in groups], k=1)[0]
        additional.append(_bundle(str(pick.get("itemId") or ""), max(1, as_int(pick.get("itemCount"), 1))))
    granted = _grant(call_obj, [main, *additional], "building_workshop")
    call_obj.extra.update({"results": main, "additional": additional, "recoverCost": 0})
    call_obj.touch("inventory", "status")
    return finish(call_obj, "inventory", "status")


@router.post("/building/workshopDecomposition")
async def building_workshop_decomposition(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    furni_id = body_id(call_obj.body, "furniId", "id")
    times = max(1, as_int(call_obj.body.get("times"), 1))
    furniture = as_dict(as_dict(_building_table().get("customData")).get("furnitures"))
    definition = as_dict(furniture.get(furni_id))
    if not definition:
        return fail(f"unknown furniture: {furni_id}")
    if not bool(definition.get("canBeDestroy", True)):
        return fail(f"furniture cannot be decomposed: {furni_id}")
    stock = as_dict(ensure_dict(_building(call_obj), "furniture").get(furni_id))
    have = as_int(stock.get("count"), 0)
    if have < times:
        return fail(f"not enough furniture: need {times}, have {have}")
    stock["count"] = have - times
    stock.setdefault("inUse", 0)
    output_id = str(definition.get("processedProductId") or "")
    output_count = max(1, as_int(definition.get("processedProductCount"), 1)) * times
    granted = _grant(call_obj, [_bundle(output_id, output_count)], "building_decomposition") if output_id else []
    call_obj.extra["results"] = granted[0] if granted else None
    call_obj.touch("building", "inventory")
    return finish(call_obj, "building", "inventory")


def _diy_solution(raw) -> dict:
    source = as_dict(raw)
    return {
        "wallPaper": source.get("wallPaper"),
        "floor": source.get("floor"),
        "carpet": as_list(source.get("carpet")),
        "other": as_list(source.get("other")),
    }


def _furniture_required(solution: dict) -> dict[str, int]:
    required: dict[str, int] = {}
    for key in ("carpet", "other"):
        for item in as_list(solution.get(key)):
            furni_id = str(as_dict(item).get("id") or "")
            if furni_id:
                required[furni_id] = required.get(furni_id, 0) + 1
    return required


def _recompute_furniture_in_use(building: dict) -> int:
    furniture = as_dict(building.get("furniture"))
    for item in furniture.values():
        if isinstance(item, dict):
            item["inUse"] = 0
    total = 0
    for bucket in as_dict(building.get("rooms")).values():
        if not isinstance(bucket, dict):
            continue
        for node in bucket.values():
            if not isinstance(node, dict):
                continue
            solution = as_dict(node.get("diySolution"))
            for key in ("carpet", "other"):
                for entry in as_list(solution.get(key)):
                    furni_id = str(as_dict(entry).get("id") or "")
                    if furni_id in furniture and isinstance(furniture[furni_id], dict):
                        furniture[furni_id]["inUse"] = as_int(furniture[furni_id].get("inUse"), 0) + 1
                        total += 1
    return total


@router.post("/building/changeDiySolution")
async def building_change_diy_solution(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    building = _building(call_obj)
    slot = _slot(building, slot_id)
    if not slot or as_int(slot.get("state"), 0) != 2:
        return fail(f"room slot is not ready: {slot_id}")
    node = _room_node(building, slot_id, create=True)
    if node is None:
        return fail(f"unknown room slot: {slot_id}")
    solution = _diy_solution(call_obj.body.get("solution"))
    furniture = as_dict(building.get("furniture"))
    for furni_id, count in _furniture_required(solution).items():
        have = as_int(as_dict(furniture.get(furni_id)).get("count"), 0)
        if have < count:
            return fail(f"not enough furniture: {furni_id} need {count}, have {have}")
    node["diySolution"] = solution
    node["comfort"] = sum(
        as_int(as_dict(as_dict(as_dict(_building_table().get("customData")).get("furnitures")).get(str(as_dict(item).get("id")))).get("comfort"), 0)
        for key in ("carpet", "other")
        for item in as_list(solution.get(key))
    )
    node.setdefault("lockQueue", [0, 0, 0, 0, 0])
    _recompute_furniture_in_use(building)
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/setPrivateDormOwner")
async def building_set_private_dorm_owner(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "slotId", "roomSlotId")
    inst_id = as_int(first_value(call_obj.body, "charInsId", "charInstId", default=-1), -1)
    building = _building(call_obj)
    slot = _slot(building, slot_id)
    if not slot or str(slot.get("roomId") or "") != "PRIVATE":
        return fail(f"not a private dorm room: {slot_id}")
    if inst_id > 0 and str(inst_id) not in as_dict(as_dict(call_obj.user.get("troop")).get("chars")):
        return fail(f"unknown charInstId: {inst_id}")
    node = _room_node(building, slot_id, create=True)
    if node is None:
        return fail(f"unknown room slot: {slot_id}")
    node["owners"] = [inst_id] if inst_id > 0 else []
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/confirmPrivateDormIntimacy")
async def building_confirm_private_dorm_intimacy(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    inst_id = as_int(call_obj.body.get("charInstId"), -1)
    chars = as_dict(as_dict(call_obj.user.get("troop")).get("chars"))
    char = as_dict(chars.get(str(inst_id)))
    if not char:
        return fail(f"unknown charInstId: {inst_id}")
    char["favorPoint"] = min(255, as_int(char.get("favorPoint"), 0) + 5)
    building = _building(call_obj)
    pending = as_dict(building.get("privateIntimacy"))
    pending.pop(str(inst_id), None)
    building["privateIntimacy"] = pending
    call_obj.touch("building", "troop")
    return finish(call_obj, "building", "troop")


@router.post("/building/upgradeDiyLevel")
async def building_upgrade_diy_level(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id = body_id(call_obj.body, "roomSlotId", "slotId")
    building = _building(call_obj)
    slot = _slot(building, slot_id)
    if not slot:
        return fail(f"unknown room slot: {slot_id}")
    current = max(0, as_int(slot.get("diyLevel"), 0))
    target = max(current + 1, as_int(call_obj.body.get("targetLevel"), current + 1))
    slot["diyLevel"] = target
    node = _room_node(building, slot_id, create=True)
    if node is not None:
        node["diyLevel"] = target
    call_obj.touch("building")
    return finish(call_obj, "building")


def _preset_map(building: dict) -> dict:
    return ensure_dict(building, "diyPresetSolutions")


@router.post("/building/saveDiyPresetSolution")
async def building_save_diy_preset_solution(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    room_type = body_id(call_obj.body, "roomType")
    if not room_type:
        return fail("roomType required")
    solution_id = as_int(call_obj.body.get("solutionId"), 0)
    presets = _preset_map(_building(call_obj))
    bucket = ensure_dict(presets, room_type)
    if solution_id <= 0:
        solution_id = max([as_int(key, 0) for key in bucket] + [0]) + 1
    bucket[str(solution_id)] = {
        "name": body_id(call_obj.body, "name"),
        "roomType": room_type,
        "solution": _diy_solution(call_obj.body.get("solution")),
        "thumbnail": str(call_obj.body.get("thumbnail") or ""),
    }
    call_obj.touch("building")
    call_obj.extra["solutionId"] = solution_id
    return finish(call_obj, "building")


@router.post("/building/changePresetName")
async def building_change_preset_name(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    solution_id = as_int(call_obj.body.get("solutionId"), 0)
    presets = _preset_map(_building(call_obj))
    found = None
    for bucket in presets.values():
        if isinstance(bucket, dict) and isinstance(bucket.get(str(solution_id)), dict):
            found = bucket[str(solution_id)]
            break
    if not found:
        return fail(f"preset solution not found: {solution_id}")
    found["name"] = body_id(call_obj.body, "name")
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/getThumbnailUrl")
async def building_get_thumbnail_url(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    requested = call_obj.body.get("solutionId")
    if not isinstance(requested, list):
        requested = [requested] if requested is not None else []
    presets = _preset_map(_building(call_obj))
    by_id = {}
    for bucket in presets.values():
        if not isinstance(bucket, dict):
            continue
        for key, value in bucket.items():
            if isinstance(value, dict):
                by_id[str(key)] = str(value.get("thumbnail") or "")
    return {"url": [by_id.get(str(solution_id), "") for solution_id in requested]}


@router.post("/building/setBuildingAssist")
async def building_set_assist(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    assist_type = as_int(call_obj.body.get("type"), -1)
    inst_id = as_int(call_obj.body.get("charInstId"), -1)
    if not 0 <= assist_type <= 4:
        return fail(f"type must be 0..4: {assist_type}")
    building = _building(call_obj)
    assist = ensure_list(building, "assist")
    while len(assist) < 5:
        assist.append(-1)
    if inst_id > 0:
        for index in range(5):
            if as_int(assist[index], -1) == inst_id and index != assist_type:
                assist[index] = -1
    assist[assist_type] = inst_id if inst_id > 0 else -1
    if inst_id > 0 and str(inst_id) not in as_dict(as_dict(call_obj.user.get("troop")).get("chars")):
        return fail(f"unknown charInstId: {inst_id}")
    chars = ensure_dict(building, "chars")
    chars.setdefault(str(inst_id), {"lastApAddTime": now_ts()}) if inst_id > 0 else None
    call_obj.touch("building")
    return finish(call_obj, "building")


def _increase_favor(call_obj: FeatureCall, inst_id: int) -> bool:
    chars = as_dict(as_dict(call_obj.user.get("troop")).get("chars"))
    char = as_dict(chars.get(str(inst_id)))
    if not char:
        return False
    char["favorPoint"] = min(255, as_int(char.get("favorPoint"), 0) + 1)
    call_obj.touch("troop")
    return True


def _favor_for_inst(call_obj: FeatureCall, inst_id: int) -> bool:
    chars = as_dict(as_dict(call_obj.user.get("troop")).get("chars"))
    char = as_dict(chars.get(str(inst_id)))
    if not char:
        return False
    char["favorPoint"] = min(255, as_int(char.get("favorPoint"), 0) + 1)
    call_obj.touch("troop")
    return True


@router.post("/building/gainIntimacy")
async def building_gain_intimacy(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    inst_id = as_int(call_obj.body.get("charInstId"), -1)
    if not _increase_favor(call_obj, inst_id):
        return fail(f"unknown charInstId: {inst_id}")
    return finish(call_obj, "troop")


@router.post("/building/gainAssistIntimacy")
async def building_gain_assist_intimacy(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    if call_obj.body.get("charInstId") is None:
        return fail("charInstId is required")
    inst_id = as_int(call_obj.body.get("charInstId"), -1)
    if not _increase_favor(call_obj, inst_id):
        return fail(f"unknown charInstId: {inst_id}")
    return finish(call_obj, "troop")


@router.post("/building/gainAllIntimacy")
async def building_gain_all_intimacy(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    normal = 0
    assist_count = 0
    private_count = 0
    seen: set[int] = set()
    for key, char in as_dict(building.get("chars")).items():
        inst_id = as_int(as_dict(char).get("id"), as_int(key, -1))
        if inst_id > 0 and str(as_dict(char).get("roomSlotId") or ""):
            if _favor_for_inst(call_obj, inst_id):
                normal += 1
                seen.add(inst_id)
    social = ensure_dict(call_obj.user, "social")
    for slot in as_list(social.get("assistCharList")):
        inst_id = as_int(as_dict(slot).get("charInstId"), -1)
        if inst_id > 0 and inst_id not in seen and _favor_for_inst(call_obj, inst_id):
            assist_count += 1
            seen.add(inst_id)
    for node in as_dict(as_dict(building.get("rooms")).get("PRIVATE")).values():
        for raw_inst in as_list(as_dict(node).get("owners")):
            inst_id = as_int(raw_inst, -1)
            if inst_id > 0 and inst_id not in seen and _favor_for_inst(call_obj, inst_id):
                private_count += 1
                seen.add(inst_id)
    call_obj.extra.update({"normal": normal, "assist": assist_count, "private": private_count})
    return finish(call_obj, "troop")


@router.post("/building/getAssistReport")
async def building_get_assist_report(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    reports = building.get("assistReports")
    if not isinstance(reports, list):
        single = building.get("assistReport")
        reports = [single] if isinstance(single, dict) else []
    return {"reports": reports, "playerDataDelta": {"deleted": {}, "modified": {}}}


@router.post("/building/sendEmoji")
async def building_send_emoji(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    friend_id = body_id(call_obj.body, "friendId")
    emoji = body_id(call_obj.body, "emoji")
    if not friend_id or not emoji:
        return fail("friendId and emoji are required")
    target = account_by_uid(as_int(friend_id, -1))
    if not target:
        return fail(f"unknown friend: {friend_id}")
    target_user = player_data(target)
    target_building = ensure_dict(target_user, "building")
    emojis = ensure_dict(target_building, "emojis")
    emojis[str(call_obj.account.get("uid") or "")] = {
        "friendId": str(call_obj.account.get("uid") or ""),
        "emoji": emoji,
        "ts": now_ts(),
    }
    save_player(target, target_user)
    call_obj.extra["nextTs"] = now_ts() + 60
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/getClueBox")
async def building_get_clue_box(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    box = []
    if node is not None:
        for entry in as_list(node.get("receiveStock")):
            if isinstance(entry, dict):
                box.append(entry)
    call_obj.delta.setdefault("modified", {})["pushFlags"] = {}
    return {"box": box, "playerDataDelta": call_obj.delta}


@router.post("/building/getDailyClue")
async def building_get_daily_clue(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    _ensure_daily_clue(call_obj, node)
    pending = node.get("dailyReward")
    if not isinstance(pending, dict):
        return fail("daily clue already claimed")
    own = ensure_list(node, "ownStock")
    own.append(pending)
    node["dailyReward"] = None
    node["clueProduceTs"] = _day_start()
    call_obj.touch("building")
    return _clue_result(call_obj)


@router.post("/building/getMeetingroomReward")
async def building_get_meetingroom_reward(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    raw_types = call_obj.body.get("type")
    count = len(as_list(raw_types)) if isinstance(raw_types, list) and raw_types else 1
    reward = [ _bundle("SOCIAL_PT", 20, "SOCIAL_PT") for _ in range(count)]
    granted = _grant(call_obj, reward, "building_meeting")
    social = ensure_dict(node, "socialReward")
    social["daily"] = 0
    social["search"] = 0
    call_obj.extra["rewards"] = granted
    call_obj.touch("building")
    return finish(call_obj, "building", "status")


@router.post("/building/startInfoShare")
async def building_start_info_share(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    board = ensure_dict(node, "board")
    used = {str(value) for value in board.values()}
    cleared = list(board.keys())
    board.clear()
    own = ensure_list(node, "ownStock")
    own[:] = [entry for entry in own if str(as_dict(entry).get("id") or "") not in used]
    for entry in own:
        if isinstance(entry, dict):
            entry["inUse"] = 0
    now = now_ts()
    node["infoShare"] = {"ts": now + 86400, "reward": 0}
    node["clueExchangeStartedTs"] = now
    node["clueExchangeReady"] = False
    _deleted_board(call_obj, slot_id, cleared)
    call_obj.touch("building")
    return _clue_result(call_obj)


@router.post("/building/getInfoShareReward")
async def building_get_info_share_reward(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    share = ensure_dict(node, "infoShare")
    share.setdefault("ts", 0)
    share.setdefault("reward", 0)
    now = now_ts()
    claimable = as_int(share.get("reward"), 0) == 1 or (as_int(share.get("ts"), 0) > 0 and now >= as_int(share.get("ts"), 0))
    granted = []
    if claimable:
        granted = _grant(call_obj, [_bundle("SOCIAL_PT", 210, "SOCIAL_PT")], "building_info_share")
        share["reward"] = 0
        share["ts"] = 0
    visitors = _visitor_rows(call_obj.user)
    call_obj.extra["list"] = visitors
    call_obj.extra["reward"] = granted
    call_obj.touch("building")
    return _clue_result(call_obj)


@router.post("/building/putClueToTheBoard")
@router.post("/building/putClueToTheBoardAuto")
async def building_put_clue_to_board(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    own = ensure_list(node, "ownStock")
    board = ensure_dict(node, "board")
    clue_id = body_id(call_obj.body, "clueId")
    requested = call_obj.body.get("clues")
    if not isinstance(requested, list):
        requested = call_obj.body.get("clueIds")
    wanted = [str(value) for value in as_list(requested)]
    placed = 0
    targets = []
    if clue_id:
        targets = [clue_id]
    elif wanted:
        targets = wanted
    else:
        targets = [str(as_dict(entry).get("id") or "") for entry in own if as_dict(entry).get("inUse") == 0]
    for target_id in targets:
        clue = next((entry for entry in own if str(as_dict(entry).get("id") or "") == target_id), None)
        if not isinstance(clue, dict) or as_int(clue.get("inUse"), 0) != 0:
            continue
        faction = str(clue.get("type") or "")
        if not faction or faction in board:
            continue
        clue["inUse"] = 1
        board[faction] = target_id
        placed += 1
    if not placed:
        return fail("no clue can be placed on the board")
    call_obj.extra.update({"count": placed, "putCount": placed})
    call_obj.touch("building")
    return _clue_result(call_obj)


@router.post("/building/takeClueFromBoard")
async def building_take_clue_from_board(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    board = ensure_dict(node, "board")
    faction = body_id(call_obj.body, "type")
    clue_id = str(board.get(faction) or "")
    if not faction or not clue_id:
        return fail(f"no {faction} clue on the board")
    board.pop(faction, None)
    own = ensure_list(node, "ownStock")
    found = next((entry for entry in own if str(as_dict(entry).get("id") or "") == clue_id), None)
    if isinstance(found, dict):
        found["inUse"] = 0
    else:
        own.append({"id": clue_id, "type": faction, "inUse": 0})
    _deleted_board(call_obj, slot_id, [faction])
    call_obj.touch("building")
    return _clue_result(call_obj)


@router.post("/building/receiveClueToStock")
async def building_receive_clue_to_stock(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    receive = ensure_list(node, "receiveStock")
    own = ensure_list(node, "ownStock")
    ids = {str(value) for value in as_list(call_obj.body.get("clues"))}
    moved = []
    remain = []
    for entry in receive:
        if isinstance(entry, dict) and str(entry.get("id") or "") in ids:
            moved.append(entry)
            own.append(entry)
        else:
            remain.append(entry)
    node["receiveStock"] = remain
    if not moved:
        return fail("no matching received clue")
    call_obj.touch("building")
    return _clue_result(call_obj)


def _delete_clue(call_obj: FeatureCall, stock_key: str) -> dict:
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    clue_id = body_id(call_obj.body, "clueId", "id")
    stock = ensure_list(node, stock_key)
    original = len(stock)
    stock[:] = [entry for entry in stock if str(as_dict(entry).get("id") or "") != clue_id]
    if len(stock) == original:
        return fail(f"clue not found: {clue_id}")
    call_obj.touch("building")
    return _clue_result(call_obj)


@router.post("/building/deleteOwnClue")
async def building_delete_own_clue(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    return _delete_clue(call_obj, "ownStock")


@router.post("/building/deleteReceiveClue")
async def building_delete_receive_clue(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    return _delete_clue(call_obj, "receiveStock")


def _send_clue(call_obj: FeatureCall, friend_id: str, clue_id: str) -> dict:
    if not friend_id or not clue_id:
        return fail("friendId and clueId are required")
    target = account_by_uid(as_int(friend_id, -1))
    if not target:
        return fail(f"unknown friend: {friend_id}")
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    own = ensure_list(node, "ownStock")
    clue = next((entry for entry in own if str(as_dict(entry).get("id") or "") == clue_id), None)
    if not isinstance(clue, dict):
        return fail(f"clue not in stock: {clue_id}")
    target_user = player_data(target)
    _target_slot, target_node = _meeting_node(ensure_dict(target_user, "building"), create=True)
    if target_node is None:
        return fail(f"friend has no MEETING room: {friend_id}")
    own.remove(clue)
    clue["inUse"] = 0
    ensure_list(target_node, "receiveStock").append(clue)
    social = ensure_dict(node, "socialReward")
    social["search"] = as_int(social.get("search"), 0) + 20
    _grant(call_obj, [_bundle("SOCIAL_PT", 20, "SOCIAL_PT")], "building_clue_send")
    save_player(target, target_user)
    call_obj.touch("building")
    return _clue_result(call_obj)


@router.post("/building/sendClue")
async def building_send_clue(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    return _send_clue(call_obj, body_id(call_obj.body, "friendId"), body_id(call_obj.body, "clueId"))


@router.post("/building/sendClueAuto")
async def building_send_clue_auto(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    friend = social_service.load_friend(call_obj.user)
    friend_ids = social_service.friend_uids(friend)
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    clue_id = next((str(as_dict(entry).get("id") or "") for entry in as_list(node.get("ownStock")) if as_dict(entry).get("id")), "")
    if not clue_id or not friend_ids:
        return fail("no sendable clue or friend")
    return _send_clue(call_obj, friend_ids[0], clue_id)


@router.post("/building/getMessageBoardContent")
async def building_get_message_board_content(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    _slot_id, node = _meeting_node(building, create=True)
    data = _message_board_visitors(call_obj.user)
    now = now_ts()
    last_show = 0
    if node is not None:
        leave = ensure_dict(node, "messageLeave")
        last_show = as_int(leave.get("lastShowTs"), 0)
        leave["lastShowTs"] = now
        leave["lastUpdateSpTs"] = now
    call_obj.extra.update(data)
    call_obj.extra["lastShowTs"] = last_show
    call_obj.touch("building")
    return finish(call_obj, "building")


@router.post("/building/getOthersMessageBoardContent")
async def building_get_others_message_board_content(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    uid = body_id(call_obj.body, "uid", "friendId")
    target = account_by_uid(as_int(uid, -1))
    if not target:
        return fail(f"unknown player: {uid}")
    target_user = player_data(target)
    data = _message_board_visitors(target_user)
    call_obj.extra["thisWeekVisitors"] = data["thisWeekVisitors"]
    return finish(call_obj, "building")


@router.post("/building/confirmMessageBoardReward")
async def building_confirm_message_board_reward(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    _slot_id, node = _meeting_node(_building(call_obj), create=True)
    if node is None:
        return fail("no MEETING room")
    leave = ensure_dict(node, "messageLeave")
    sp = ensure_dict(leave, "sp")
    unclaimed = max(0, as_int(sp.get("thisWeek"), 0))
    if unclaimed <= 0:
        return fail("no message board reward to claim")
    gain = max(30, unclaimed * 30)
    granted = _grant(call_obj, [_bundle("SOCIAL_PT", gain, "SOCIAL_PT")], "building_message_board")
    sp["thisWeek"] = 0
    sp["lastWeek"] = 0
    sp["thisWeekSum"] = as_int(sp.get("thisWeekSum"), 0) + gain
    node["received"] = 1
    call_obj.extra["reward"] = granted
    call_obj.touch("building")
    return finish(call_obj, "building", "status")


def _visit_snapshot(target: dict, uid: str) -> dict:
    status = as_dict(target.get("status"))
    building = as_dict(target.get("building"))
    troop_chars = as_dict(as_dict(target.get("troop")).get("chars"))
    building_chars = as_dict(building.get("chars"))
    chars = {}
    for key, value in building_chars.items():
        if not isinstance(value, dict):
            continue
        chars[key] = {
            "charId": str(value.get("charId") or as_dict(troop_chars.get(key)).get("charId") or ""),
            "skin": str(as_dict(troop_chars.get(key)).get("skin") or ""),
            "roomSlotId": str(value.get("roomSlotId") or ""),
            "index": as_int(value.get("index"), -1),
        }
    rooms = {}
    for room_type in ("DORMITORY", "MEETING", "PRIVATE"):
        bucket = as_dict(as_dict(building.get("rooms")).get(room_type))
        if bucket:
            rooms[room_type] = bucket
    music = as_dict(building.get("music"))
    secretary = str(status.get("secretary") or "")
    secretary_skin = str(status.get("secretarySkinId") or "")
    owner = {
        "uid": str(uid),
        "nickName": str(status.get("nickName") or "博士"),
        "nickNumber": str(status.get("nickNumber") or "0"),
        "level": as_int(status.get("level"), 1),
        "avatar": as_dict(status.get("avatar")),
        "secretary": secretary,
        "secretarySkinId": secretary_skin,
        "secretarySkinSp": bool(status.get("secretarySkinSp")),
        "nameCardSkinId": "nc_rhodes_default",
        "nameCardSkinTmpl": 0,
    }
    return {
        "owner": owner,
        "chars": chars,
        "roomSlots": as_dict(building.get("roomSlots")),
        "rooms": rooms,
        "music": {"selected": str(music.get("selected") or "")},
    }


@router.post("/building/visitBuilding")
async def building_visit_building(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    friend_id = body_id(call_obj.body, "friendId", "uid")
    target = account_by_uid(as_int(friend_id, -1))
    if not target:
        return fail(f"unknown friend: {friend_id}")
    if str(target.get("uid")) == str(call_obj.account.get("uid")):
        return fail("cannot visit your own building")
    target_user = player_data(target)
    target_building = ensure_dict(target_user, "building")
    visitors = ensure_list(target_building, "recentVisitors")
    status = _status(call_obj)
    my_uid = str(status.get("uid") or call_obj.account.get("uid") or "")
    now = now_ts()
    today = _day_start(now)
    existing = next((entry for entry in visitors if str(as_dict(entry).get("uid") or "") == my_uid), None)
    repeat_today = isinstance(existing, dict) and as_int(existing.get("ts"), 0) >= today
    if isinstance(existing, dict):
        existing.update({
            "nickName": str(status.get("nickName") or "博士"),
            "nickNumber": str(status.get("nickNumber") or "0"),
            "secretary": str(status.get("secretary") or ""),
            "secretarySkinId": str(status.get("secretarySkinId") or ""),
            "level": as_int(status.get("level"), 1),
            "avatar": as_dict(status.get("avatar")),
            "ts": now,
            "visitCount": as_int(existing.get("visitCount"), 1) + 1,
        })
    else:
        visitors.append({
            "uid": my_uid,
            "nickName": str(status.get("nickName") or "博士"),
            "nickNumber": str(status.get("nickNumber") or "0"),
            "secretary": str(status.get("secretary") or ""),
            "secretarySkinId": str(status.get("secretarySkinId") or ""),
            "secretarySkinSp": bool(status.get("secretarySkinSp")),
            "avatar": as_dict(status.get("avatar")),
            "level": as_int(status.get("level"), 1),
            "ts": now,
            "visitCount": 1,
        })
    target_building["recentVisitors"] = visitors[-100:]
    if not repeat_today:
        _target_slot, target_meeting = _meeting_node(target_building, create=True)
        if target_meeting is not None:
            leave = ensure_dict(target_meeting, "messageLeave")
            sp = ensure_dict(leave, "sp")
            leave["lastVisitTs"] = now
            leave["lastUpdateSpTs"] = now
            sp["thisWeek"] = as_int(sp.get("thisWeek"), 0) + 30
    save_player(target, target_user)
    granted = _grant(call_obj, [_bundle("SOCIAL_PT", 30, "SOCIAL_PT")], "building_visit")
    snapshot = _visit_snapshot(target_user, friend_id)
    call_obj.extra.update({
        "snapshot": snapshot,
        "visitorList": _visitor_rows(target_user),
        "rewards": granted,
        "notice": 0,
    })
    call_obj.touch("status", "building")
    return finish(call_obj, "status", "building")


def _training_node(building: dict) -> tuple[str, dict] | tuple[None, None]:
    bucket = as_dict(as_dict(building.get("rooms")).get("TRAINING"))
    for slot_id, node in bucket.items():
        if isinstance(node, dict):
            return str(slot_id), node
    return None, None


@router.post("/building/upgradeSpecialization")
async def building_upgrade_specialization(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    skill_index = as_int(call_obj.body.get("skillIndex"), -1)
    slot_id, node = _training_node(_building(call_obj))
    if node is None:
        return fail("no TRAINING room")
    trainee = as_dict(node.get("trainee"))
    inst_id = as_int(trainee.get("charInstId"), -1)
    if inst_id <= 0 or as_int(trainee.get("state"), 0) not in (1, 3):
        return fail("no trainee is assigned to the training room")
    chars = as_dict(as_dict(call_obj.user.get("troop")).get("chars"))
    char = as_dict(chars.get(str(inst_id)))
    if not char:
        return fail(f"unknown charInstId: {inst_id}")
    definition = game_data.character(str(char.get("charId") or "")) or {}
    skills_def = as_list(definition.get("skills"))
    if skill_index < 0 or skill_index >= len(skills_def):
        return fail(f"invalid skillIndex: {skill_index}")
    skill_def = as_dict(skills_def[skill_index])
    conds = as_list(skill_def.get("levelUpCostCond"))
    char_skills = as_list(char.get("skills"))
    current = as_int(as_dict(char_skills[skill_index] if skill_index < len(char_skills) else {}).get("specializeLevel"), 0)
    if current >= len(conds):
        return fail(f"skill is already fully specialized: {current}")
    cond = as_dict(conds[current])
    error = _take_bundles(call_obj, as_list(cond.get("levelUpCost")))
    if error:
        return fail(error)
    trainee.update({
        "state": 1,
        "targetSkill": skill_index,
        "processPoint": max(1, as_int(cond.get("lvlUpTime"), 1)),
        "speed": 1.0 + float(as_dict(node.get("buff")).get("speed") or 0),
    })
    node["state"] = 1
    node["lastUpdateTime"] = now_ts()
    call_obj.touch("building", "inventory")
    return finish(call_obj, "building", "inventory")


@router.post("/building/completeUpgradeSpecialization")
async def building_complete_upgrade_specialization(request: Request):
    call_obj = await call(request)
    if not call_obj:
        return auth_error()
    building = _building(call_obj)
    bucket = as_dict(as_dict(building.get("rooms")).get("TRAINING"))
    chars = as_dict(as_dict(call_obj.user.get("troop")).get("chars"))
    completed = 0
    now = now_ts()
    for node in bucket.values():
        if not isinstance(node, dict):
            continue
        trainee = as_dict(node.get("trainee"))
        if as_int(trainee.get("state"), 0) != 1:
            continue
        remaining = as_int(trainee.get("processPoint"), 0)
        last = as_int(node.get("lastUpdateTime"), now)
        if last > 0 and now > last:
            remaining = max(0, remaining - int((now - last) * max(0.01, float(trainee.get("speed") or 1))))
            trainee["processPoint"] = remaining
            node["lastUpdateTime"] = now
        if remaining > 0:
            continue
        inst_id = as_int(trainee.get("charInstId"), -1)
        skill_index = as_int(trainee.get("targetSkill"), -1)
        char = as_dict(chars.get(str(inst_id)))
        if char and skill_index >= 0:
            skills = ensure_list(char, "skills")
            while len(skills) <= skill_index:
                skills.append({})
            current = as_int(as_dict(skills[skill_index]).get("specializeLevel"), 0)
            skills[skill_index]["specializeLevel"] = min(3, current + 1)
            skills[skill_index]["completeUpgradeTime"] = -1
            completed += 1
        trainee.update({"state": 3, "targetSkill": -1, "processPoint": 0})
        node["state"] = 0
    if not completed:
        return fail("no completed specialization training")
    call_obj.touch("building", "troop")
    return finish(call_obj, "building", "troop")
