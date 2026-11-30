"""Server-owned base simulation.

The client only renders what the server sends for trading orders, meeting
clues and drone (labor) recovery.  Without a tick those rooms stay frozen at
``0/10`` or never accumulate clues, which is what players see as "the room
does nothing".  This module advances the server-owned parts of ``user
["building"]`` and reports whether anything changed so the caller can persist
and emit a delta.
"""

from __future__ import annotations

import math
import random
import time

from . import game_data

TRADING_BASE_SECONDS = 3600.0
CLUE_EXCHANGE_POINTS = 7200000.0
CLUE_FACTIONS = ("RHINE", "PENGUIN", "BLACKSTEEL", "URSUS", "GLASGOW", "KJERAG")
LABOR_POINT_PER_DRONE = 360.0
HIRE_REFRESH_POINT = 4320000.0
CHAR_AP_MAX = 8640000
CHAR_AP_PER_SECOND = 360000.0 / 3600.0


def _table() -> dict:
    return game_data.excel("building_data.json") or {}


def _phases(room_id: str) -> list:
    name = {
        "TRADING": "tradingData",
        "MANUFACTURE": "manufactData",
        "MEETING": "meetingData",
    }.get(room_id)
    data = _table().get(name) if name else None
    phases = data.get("phases") if isinstance(data, dict) else None
    return phases if isinstance(phases, list) else []


def _phase(room_id: str, level: int) -> dict:
    phases = _phases(room_id)
    if not phases:
        return {}
    index = max(0, min(max(1, level), len(phases)) - 1)
    return phases[index] if isinstance(phases[index], dict) else {}


def _as_int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def tick_building(user: dict, now: int | None = None) -> bool:
    """Advance server-owned building state; return True when it changed."""
    moment = int(now if now is not None else time.time())
    building = user.get("building")
    if not isinstance(building, dict):
        return False
    dirty = _tick_labor(building, moment)
    dirty |= _tick_trading(building, moment)
    dirty |= _tick_meeting(user, building, moment)
    dirty |= _tick_hire(building, moment)
    dirty |= _tick_training(building, moment)
    dirty |= _tick_chars_ap(building, moment)
    return dirty


def _tick_hire(building: dict, now: int) -> bool:
    hire = _as_dict(_as_dict(building.get("rooms")).get("HIRE"))
    slots = _as_dict(building.get("roomSlots"))
    dirty = False
    for slot_id, node in list(hire.items()):
        if not isinstance(node, dict):
            continue
        slot = _as_dict(slots.get(slot_id))
        level = max(1, _as_int(slot.get("level"), 1))
        cap = 3 if level >= 3 else (2 if level >= 2 else 1)
        last = _as_int(node.get("lastUpdateTime"), 0)
        if last <= 0 or last > now:
            node["lastUpdateTime"] = now
            dirty = True
            continue
        speed = _as_num(node.get("speed"), 100.0)
        if speed <= 0:
            speed = 100.0
        points = _as_num(node.get("processPoint"), 0.0) + (now - last) * speed
        count = _as_int(node.get("refreshCount"), 0)
        while points >= HIRE_REFRESH_POINT and count < cap:
            points -= HIRE_REFRESH_POINT
            count += 1
        if points >= HIRE_REFRESH_POINT:
            points = HIRE_REFRESH_POINT
        if count != _as_int(node.get("refreshCount"), 0):
            node["refreshCount"] = count
            dirty = True
        if int(points) != _as_int(node.get("processPoint"), 0):
            node["processPoint"] = int(points)
            dirty = True
        node["lastUpdateTime"] = now
    return dirty


def _tick_training(building: dict, now: int) -> bool:
    training = _as_dict(_as_dict(building.get("rooms")).get("TRAINING"))
    dirty = False
    for node in training.values():
        if not isinstance(node, dict):
            continue
        trainee = _as_dict(node.get("trainee"))
        if _as_int(trainee.get("state"), 0) != 1:
            continue
        last = _as_int(node.get("lastUpdateTime"), 0)
        if last <= 0 or last > now:
            node["lastUpdateTime"] = now
            dirty = True
            continue
        elapsed = min(600, max(0, now - last))
        speed = max(0.01, _as_num(trainee.get("speed"), 1.0))
        left = _as_num(trainee.get("processPoint"), 0.0) - elapsed * speed
        node["lastUpdateTime"] = now
        if left > 0:
            trainee["processPoint"] = int(round(left))
        else:
            trainee["processPoint"] = 0
            trainee["state"] = 3
            node["state"] = 0
        dirty = True
    return dirty


def _dorm_recover(comfort: int, level: int) -> float:
    phases = _as_list(_as_dict(_table().get("dormData")).get("phases"))
    base = 160.0
    if phases:
        index = max(0, min(len(phases) - 1, level - 1))
        base = _as_num(_as_dict(phases[index]).get("manpowerRecover"), 160.0)
    return base + comfort / 25.0


def _tick_chars_ap(building: dict, now: int) -> bool:
    chars = _as_dict(building.get("chars"))
    if not chars:
        return False
    slots = _as_dict(building.get("roomSlots"))
    rooms = _as_dict(building.get("rooms"))
    dirty = False
    for char in chars.values():
        if not isinstance(char, dict):
            continue
        last = _as_int(char.get("lastApAddTime"), 0)
        if last <= 0 or last > now:
            char["lastApAddTime"] = now
            dirty = True
            continue
        elapsed = min(600, max(0, now - last))
        if elapsed <= 0:
            continue
        slot_id = str(char.get("roomSlotId") or "")
        room_type = ""
        level = 1
        node = {}
        slot = _as_dict(slots.get(slot_id)) if slot_id else {}
        if slot:
            room_type = str(slot.get("roomId") or "")
            level = max(1, _as_int(slot.get("level"), 1))
            node = _as_dict(_as_dict(rooms.get(room_type)).get(slot_id))
        if room_type == "DORMITORY":
            rate = _dorm_recover(_as_int(node.get("comfort"), 0), level)
        elif room_type in ("MANUFACTURE", "TRADING") and _as_int(node.get("state"), 0) != 1:
            rate = 0.0
        elif room_type:
            rate = -CHAR_AP_PER_SECOND
        else:
            rate = 0.0
        ap = _as_int(char.get("ap"), CHAR_AP_MAX)
        if rate == 0:
            if ap != CHAR_AP_MAX and room_type != "DORMITORY":
                char["lastApAddTime"] = now
                continue
            char["lastApAddTime"] = now
            continue
        delta = int(abs(elapsed * rate))
        if delta <= 0:
            char["lastApAddTime"] = now
            continue
        if rate < 0:
            new_ap = max(0, ap - delta)
            char["workTime"] = _as_int(char.get("workTime"), 0) + elapsed
        else:
            new_ap = min(CHAR_AP_MAX, ap + delta)
        char["ap"] = new_ap
        char["changeScale"] = 1 if new_ap < CHAR_AP_MAX else 0
        char["lastApAddTime"] = now
        dirty = True
    return dirty


def _tick_labor(building: dict, now: int) -> bool:
    labor = _as_dict(_as_dict(building.get("status")).get("labor"))
    if not labor:
        return False
    maximum = _as_int(labor.get("maxValue"), 0)
    value = _as_int(labor.get("value"), 0)
    last = _as_int(labor.get("lastUpdateTime"), 0)
    dirty = False
    if last <= 0 or last > now:
        labor["lastUpdateTime"] = now
        return True
    if maximum <= 0:
        return False
    rate = 1.0 + max(0.0, _as_num(labor.get("buffSpeed"), 0.0))
    points = _as_num(labor.get("processPoint"), 0.0) + (now - last) * rate
    gained = 0
    while points >= LABOR_POINT_PER_DRONE and value < maximum:
        points -= LABOR_POINT_PER_DRONE
        value += 1
        gained += 1
    if value >= maximum:
        points = 0
    elif points >= LABOR_POINT_PER_DRONE:
        points = LABOR_POINT_PER_DRONE - 0.01
    if gained:
        dirty = True
    if value != _as_int(labor.get("value"), 0) or int(points) != _as_int(labor.get("processPoint"), 0):
        dirty = True
    labor["value"] = value
    labor["processPoint"] = int(points)
    labor["lastUpdateTime"] = now
    return dirty


def _trading_order(inst_id: int, strategy: str = "O_GOLD") -> dict:
    if str(strategy or "").startswith("O_DIAMOND"):
        delivery = [{"id": "3004", "type": "MATERIAL", "count": 2}]
        gain = {"id": "4002", "type": "DIAMOND", "count": 1}
    else:
        delivery = [{"id": "3003", "type": "MATERIAL", "count": 2}]
        gain = {"id": "4001", "type": "GOLD", "count": 1000}
    return {
        "instId": int(inst_id),
        "delivery": delivery,
        "type": "O_GOLD" if not str(strategy or "").startswith("O_DIAMOND") else "O_DIAMOND",
        "gain": gain,
        "buff": [],
    }


def _set_state(node: dict, wanted: int) -> bool:
    if _as_int(node.get("state"), 0) == wanted:
        return False
    node["state"] = wanted
    return True


def _tick_trading(building: dict, now: int) -> bool:
    trade = _as_dict(_as_dict(building.get("rooms")).get("TRADING"))
    slots = _as_dict(building.get("roomSlots"))
    dirty = False
    for slot_id, node in list(trade.items()):
        if not isinstance(node, dict):
            continue
        slot = _as_dict(slots.get(slot_id))
        level = max(1, _as_int(slot.get("level"), 1))
        dirty |= _advance_trading(node, level, now, _as_list(slot.get("charInstIds")))
    return dirty


def _advance_trading(node: dict, level: int, now: int, char_inst_ids: list) -> bool:
    buff = node.get("buff")
    if not isinstance(buff, dict):
        buff = {}
        node["buff"] = buff
    char_speed = _as_num(buff.get("speed"), 0.0)
    if char_speed < 0:
        # Legacy nodes from the fixture ship -1 (a -100% bonus) which would
        # make every order take forever.
        char_speed = 0.31
        buff["speed"] = char_speed
    phase = _phase("TRADING", level)
    order_speed = _as_num(phase.get("orderSpeed"), 1.0)
    if order_speed <= 0:
        order_speed = 1.0
    limit = _as_int(node.get("stockLimit"), 0) or _as_int(phase.get("orderLimit"), 6)
    stock = node.get("stock")
    dirty = False
    if not isinstance(stock, list):
        stock = []
        node["stock"] = stock
        dirty = True
    on_duty = any(_as_int(value, -1) > 0 for value in char_inst_ids)
    if not on_duty:
        # No stationed operators: the client shows 进驻干员以获取订单 and the
        # room must not accrue orders.
        dirty |= _set_state(node, 0)
        if node.pop("next", None) is not None:
            dirty = True
        if node.pop("display", None) is not None:
            dirty = True
        if _as_int(node.get("completeWorkTime"), 0) != 0:
            node["completeWorkTime"] = 0
            dirty = True
        node["lastUpdateTime"] = now
        return dirty
    if len(stock) >= limit:
        dirty |= _set_state(node, 0)
        if node.pop("next", None) is not None:
            dirty = True
        if node.pop("display", None) is not None:
            dirty = True
        if _as_int(node.get("completeWorkTime"), 0) != 0:
            node["completeWorkTime"] = 0
            dirty = True
        node["lastUpdateTime"] = now
        return dirty
    dirty |= _set_state(node, 1)
    seconds = TRADING_BASE_SECONDS / max(0.0001, order_speed * (1.0 + char_speed))
    need = max(1, int(math.ceil(seconds)))
    complete = _as_int(node.get("completeWorkTime"), 0)
    if complete <= 0 or complete > now + need * 2:
        complete = now + need
    max_inst = 0
    for order in stock:
        if isinstance(order, dict):
            max_inst = max(max_inst, _as_int(order.get("instId"), 0))
    strategy = str(node.get("strategy") or "O_GOLD")
    produced = 0
    while complete <= now and len(stock) < limit:
        max_inst += 1
        stock.append(_trading_order(max_inst, strategy))
        complete += need
        produced += 1
        dirty = True
    if len(stock) >= limit:
        _set_state(node, 0)
        node.pop("next", None)
        node.pop("display", None)
        node["completeWorkTime"] = 0
        node["lastUpdateTime"] = now
        return True
    node["completeWorkTime"] = complete
    node["lastUpdateTime"] = now
    speed = order_speed * (1.0 + char_speed)
    max_point = max(1.0, need * speed)
    process = min(max_point, max(0, complete - now) * speed)
    node["next"] = {
        "order": max_inst + 1,
        "speed": speed,
        "processPoint": int(round(process)),
        "maxPoint": int(round(max_point)),
    }
    node["display"] = {"base": -100, "buff": 0}
    ap_cost = buff.get("apCost")
    if not isinstance(ap_cost, dict):
        ap_cost = {}
        buff["apCost"] = ap_cost
    self_cost = ap_cost.get("self")
    if not isinstance(self_cost, dict):
        self_cost = {}
        ap_cost["self"] = self_cost
    for inst in char_inst_ids:
        key = str(inst)
        if _as_int(inst, -1) > 0 and key not in self_cost:
            self_cost[key] = 25
    return True


def _meeting_config() -> dict:
    return _as_dict(_table().get("meetingData"))


def _clue_stock_cap() -> int:
    value = _as_int(_meeting_config().get("socialSlotNum"), 10)
    return value if value > 0 else 10


def _meeting_speed(level: int, buff_speed: float) -> float:
    config = _meeting_config()
    phases = _as_list(config.get("phases"))
    gather = 100.0
    if phases:
        index = max(0, min(len(phases) - 1, level - 1))
        gather = _as_num(_as_dict(phases[index]).get("gatheringSpeed"), 100.0) or 100.0
    basic = _as_num(config.get("basicSpeedBuff"), 0.05)
    return max(1.0, gather * (1.0 + basic + buff_speed))


def _clue_item(user: dict, faction: str, seq: int, now: int) -> dict:
    status = _as_dict(user.get("status"))
    uid = str(status.get("uid") or "0")
    chars = _as_dict(_as_dict(user.get("troop")).get("chars"))
    portraits = []
    for char in list(chars.values())[:2]:
        if isinstance(char, dict):
            portraits.append({
                "charId": str(char.get("charId") or ""),
                "level": _as_int(char.get("level"), 1),
                "evolvePhase": _as_int(char.get("evolvePhase"), 0),
                "skin": str(char.get("skin") or ""),
            })
    return {
        "id": f"{uid}#{seq}#{now}",
        "type": faction,
        "number": seq,
        "uid": _as_int(uid, 0),
        "name": str(status.get("nickName") or "博士"),
        "nickNum": str(status.get("nickNumber") or "0"),
        "chars": portraits,
        "inUse": 0,
        "ts": now,
    }


def _tick_meeting(user: dict, building: dict, now: int) -> bool:
    rooms = _as_dict(building.get("rooms"))
    meeting = _as_dict(rooms.get("MEETING"))
    if not meeting:
        return False
    slots = _as_dict(building.get("roomSlots"))
    dirty = False
    for slot_id, node in list(meeting.items()):
        if not isinstance(node, dict):
            continue
        slot = _as_dict(slots.get(slot_id))
        level = max(1, _as_int(slot.get("level"), 1))
        on_duty = sum(1 for value in _as_list(slot.get("charInstIds")) if _as_int(value, -1) > 0)
        buff = _as_dict(node.get("buff"))
        speed = _meeting_speed(level, _as_num(buff.get("speed"), 0.0))
        if _as_int(node.get("speed"), 0) != int(round(speed)):
            node["speed"] = int(round(speed))
            dirty = True
        last = _as_int(node.get("lastUpdateTime"), 0)
        points = _as_num(node.get("processPoint"), 0.0)
        if last <= 0 or last > now:
            node["lastUpdateTime"] = now
            dirty = True
            continue
        if on_duty > 0:
            if points <= 0:
                points = CLUE_EXCHANGE_POINTS
            left = points - (now - last) * speed
            stock = node.get("ownStock")
            if not isinstance(stock, list):
                stock = []
                node["ownStock"] = stock
            collected = 0
            cap = _clue_stock_cap()
            while left <= 0 and len(stock) < cap:
                faction = random.choice(CLUE_FACTIONS)
                stock.append(_clue_item(user, faction, len(stock) + 1, now))
                left += CLUE_EXCHANGE_POINTS
                collected += 1
            if collected:
                dirty = True
            left = max(0.0, left)
            if int(node.get("processPoint") or 0) != int(round(left)):
                node["processPoint"] = int(round(left))
                dirty = True
            complete = now + int(math.ceil(left / speed)) if left > 0 else now
            if _as_int(node.get("completeWorkTime"), 0) != complete:
                node["completeWorkTime"] = complete
                dirty = True
        node["lastUpdateTime"] = now
        share = node.get("infoShare")
        if isinstance(share, dict):
            share_ts = _as_int(share.get("ts"), 0)
            if share_ts > 0 and now >= share_ts and _as_int(share.get("reward"), 0) == 0:
                share["reward"] = 1
                node["clueExchangeReady"] = True
                dirty = True
    return dirty
