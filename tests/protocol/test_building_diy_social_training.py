import json
import random
import sqlite3
import sys
import time
from pathlib import Path

from conftest import DB_PATH

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import create_account  # noqa: E402


def _load(uid):
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT user_json FROM accounts WHERE uid=?", (int(uid),)).fetchone()
    assert row
    return json.loads(row[0])


def _save(uid, user):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "UPDATE accounts SET user_json=? WHERE uid=?",
            (json.dumps(user, ensure_ascii=False, separators=(",", ":")), int(uid)),
        )


def test_diy_solution_keeps_coordinates_and_comfort(client, login, test_account):
    uid = test_account["uid"]
    user = _load(uid)
    items = [
        ("furni_spirit_tree_01", {"x": 1, "y": 1, "dir": 0}, 1020),
        ("furni_goldBoat_stairs_01", {"x": 3, "y": 1, "dir": 0}, 980),
        ("furni_rhineLab_device_01", {"x": 1, "y": 4, "dir": 0}, 945),
    ]
    for furni_id, _coordinate, _comfort in items:
        user["building"].setdefault("furniture", {})[furni_id] = {"count": 5, "inUse": 0}
    _save(uid, user)

    solution = {
        "wallPaper": None,
        "floor": None,
        "carpet": [],
        "other": [
            {"id": furni_id, "coordinate": coordinate}
            for furni_id, coordinate, _comfort in items
        ],
    }
    response = client.post(
        f"{client.base_url}/building/changeDiySolution",
        headers=login["headers"],
        json={"roomSlotId": "slot_28", "solution": solution},
        timeout=20,
    ).json()
    assert response["result"] == 0, response
    node = _load(uid)["building"]["rooms"]["DORMITORY"]["slot_28"]
    assert node["comfort"] == sum(comfort for _id, _coordinate, comfort in items)
    saved = {item["id"]: item for item in node["diySolution"]["other"]}
    for furni_id, coordinate, _comfort in items:
        assert saved[furni_id]["coordinate"] == coordinate


def test_friend_clue_and_message_board_flow(client, login, test_account):
    uid = test_account["uid"]
    phone = "198" + f"{random.SystemRandom().randrange(10**8):08d}"
    friend, _created = create_account(phone, token=f"protocol_friend_{phone}", nickname="协议好友")
    friend_uid = str(friend["uid"])
    friend_headers = {"secret": friend["token"], "uid": friend_uid}
    try:
        sent = client.post(
            f"{client.base_url}/social/sendFriendRequest",
            headers=login["headers"],
            json={"friendId": friend_uid},
            timeout=20,
        ).json()
        assert sent["result"] == 0, sent
        accepted = client.post(
            f"{client.base_url}/social/processFriendRequest",
            headers=friend_headers,
            json={"friendId": uid, "action": 1},
            timeout=20,
        ).json()
        assert accepted["result"] == 0, accepted

        user = _load(uid)
        meeting = user["building"]["rooms"]["MEETING"]["slot_36"]
        meeting["clueProduceTs"] = 0
        meeting["dailyReward"] = None
        _save(uid, user)
        daily = client.post(
            f"{client.base_url}/building/getDailyClue",
            headers=login["headers"],
            json={},
            timeout=20,
        ).json()
        assert daily["result"] == 0, daily
        clue = _load(uid)["building"]["rooms"]["MEETING"]["slot_36"]["ownStock"][-1]

        delivered = client.post(
            f"{client.base_url}/building/sendClue",
            headers=login["headers"],
            json={"friendId": friend_uid, "clueId": clue["id"]},
            timeout=20,
        ).json()
        assert delivered["result"] == 0, delivered
        box = client.post(
            f"{client.base_url}/building/getClueBox",
            headers=friend_headers,
            json={},
            timeout=20,
        ).json()
        assert any(item.get("id") == clue["id"] for item in box["box"])

        visited = client.post(
            f"{client.base_url}/building/visitBuilding",
            headers=friend_headers,
            json={"friendId": uid},
            timeout=20,
        ).json()
        assert visited["result"] == 0, visited
        board = client.post(
            f"{client.base_url}/building/getMessageBoardContent",
            headers=login["headers"],
            json={},
            timeout=20,
        ).json()
        assert board["result"] == 0, board
        assert any(str(row.get("uid")) == friend_uid for row in board["thisWeekVisitors"])
        claimed = client.post(
            f"{client.base_url}/building/confirmMessageBoardReward",
            headers=login["headers"],
            json={},
            timeout=20,
        ).json()
        assert claimed["result"] == 0, claimed
        assert claimed["reward"]
    finally:
        user = _load(uid)
        friend_state = user.setdefault("friend", {})
        for key in ("list", "request", "star"):
            entries = friend_state.get(key)
            if isinstance(entries, list):
                friend_state[key] = [
                    entry
                    for entry in entries
                    if str(entry.get("uid") if isinstance(entry, dict) else entry) != friend_uid
                ]
        _save(uid, user)
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("DELETE FROM accounts WHERE uid=?", (int(friend_uid),))


def test_training_upgrade_and_complete(client, login, test_account):
    uid = test_account["uid"]
    user = _load(uid)
    slot = user["building"]["roomSlots"].get("slot_13")
    assert slot and slot["roomId"] == "TRAINING"
    slot["charInstIds"] = [123, 2]
    node = user["building"]["rooms"]["TRAINING"]["slot_13"]
    node["state"] = 0
    node["lastUpdateTime"] = int(time.time())
    node["trainee"] = {
        "charInstId": 2,
        "state": 3,
        "targetSkill": -1,
        "processPoint": 0,
        "speed": 1.0,
    }
    node["trainer"] = {"charInstId": 123, "state": 3}
    char = user["troop"]["chars"]["2"]
    char["skills"][0]["specializeLevel"] = 0
    for item in ("3303", "30074", "30053", "30104", "30084"):
        user["inventory"][item] = max(20, int(user["inventory"].get(item, 0) or 0))
    _save(uid, user)

    started = client.post(
        f"{client.base_url}/building/upgradeSpecialization",
        headers=login["headers"],
        json={"skillIndex": 0},
        timeout=20,
    ).json()
    assert started["result"] == 0, started
    trainee = _load(uid)["building"]["rooms"]["TRAINING"]["slot_13"]["trainee"]
    assert trainee["state"] == 1 and trainee["targetSkill"] == 0

    user = _load(uid)
    node = user["building"]["rooms"]["TRAINING"]["slot_13"]
    node["trainee"]["processPoint"] = 0
    node["lastUpdateTime"] = int(time.time())
    _save(uid, user)
    completed = client.post(
        f"{client.base_url}/building/completeUpgradeSpecialization",
        headers=login["headers"],
        json={},
        timeout=20,
    ).json()
    assert completed["result"] == 0, completed
    assert _load(uid)["troop"]["chars"]["2"]["skills"][0]["specializeLevel"] == 1
