#!/usr/bin/env python3
"""Exercise every building route against a disposable account.

Usage: python scripts/smoke_building_routes.py <token> [base_url]
Prints one line per route and exits non-zero when any route returns HTTP >= 500.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request


BASE = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8443"
TOKEN = sys.argv[1] if len(sys.argv) > 1 else "lab_template_test2"

CASES = [
    ("cleanRoomSlot", {"roomSlotId": "slot_53"}),
    ("buildRoom", {"roomSlotId": "slot_53", "roomId": "RECYCLE"}),
    ("assignChar", {"roomSlotId": "slot_16", "charInstIdList": [2]}),
    ("batchChangeWorkChar", {"roomSlotId": "slot_16", "charInstIdList": [2]}),
    ("batchRestChar", {"roomSlotIdList": ["slot_16"]}),
    ("changeManufactureSolution", {"roomSlotId": "slot_16", "formulaId": "1", "solutionCount": 10}),
    ("accelerateSolution", {"roomSlotId": "slot_16", "cost": 1}),
    ("settleManufacture", {"roomSlotId": "slot_16"}),
    ("assignChar", {"roomSlotId": "slot_6", "charInstIdList": [500]}),
    ("changeStrategy", {"roomSlotId": "slot_6", "strategy": "O_GOLD"}),
    ("changeSaleSolution", {"roomSlotId": "slot_6", "targetFormulaId": "O_GOLD"}),
    ("deleteOrder", {"roomSlotId": "slot_6", "orderId": 10}),
    ("accelerateOrder", {"roomSlotId": "slot_6", "cost": 1}),
    ("deliveryOrder", {"roomSlotId": "slot_6", "orderId": 1}),
    ("deliveryBatchOrder", {"slotList": ["slot_6"]}),
    ("settleSale", {"roomSlotIdList": ["slot_6"]}),
    ("workshopSynthesis", {"formulaId": "1", "times": 1}),
    ("workshopDecomposition", {"furniId": "furni_warehouse_boxes_01", "times": 1}),
    ("changeDiySolution", {"roomSlotId": "slot_28", "solution": {"wallPaper": None, "floor": None, "carpet": [], "other": []}}),
    ("setPrivateDormOwner", {"roomSlotId": "slot_47", "charInstId": 2}),
    ("confirmPrivateDormIntimacy", {"charInstId": 2}),
    ("upgradeDiyLevel", {"roomSlotId": "slot_28", "targetLevel": 1}),
    ("saveDiyPresetSolution", {"roomType": "DORMITORY", "name": "smoke", "solution": {}}),
    ("changePresetName", {"solutionId": 1, "name": "smoke2"}),
    ("getThumbnailUrl", {"solutionId": [1]}),
    ("setBuildingAssist", {"charInstIdList": [2], "type": 0}),
    ("gainIntimacy", {"charInstId": 2}),
    ("gainAssistIntimacy", {"charInstId": 2}),
    ("gainAllIntimacy", {}),
    ("getAssistReport", {}),
    ("sendEmoji", {"slotId": "slot_36", "emojiId": "emoji_1"}),
    ("getClueBox", {}),
    ("getDailyClue", {}),
    ("getMeetingroomReward", {}),
    ("putClueToTheBoardAuto", {}),
    ("takeClueFromBoard", {"slotId": "slot_36"}),
    ("receiveClueToStock", {"slotId": "slot_36"}),
    ("deleteOwnClue", {"clueId": "missing"}),
    ("deleteReceiveClue", {"clueId": "missing"}),
    ("sendClue", {"uid": "10000000", "clueId": "missing"}),
    ("sendClueAuto", {"uid": "10000000"}),
    ("getMessageBoardContent", {}),
    ("getOthersMessageBoardContent", {"uid": "10000000"}),
    ("confirmMessageBoardReward", {}),
    ("startInfoShare", {}),
    ("getInfoShareReward", {}),
    ("visitBuilding", {"friendId": "10000000"}),
    ("addPresetQueue", {"slotId": "slot_16"}),
    ("editPresetQueue", {"slotId": "slot_16", "index": 0, "queue": {"chars": []}}),
    ("useOnePresetQueue", {"slotId": "slot_16", "index": 0}),
    ("deletePresetQueue", {"slotId": "slot_16", "index": 0}),
    ("editLockQueue", {"lockPos": {"slot_28": [0, 0, 0, 0, 0]}}),
    ("changeBGM", {"musicId": "bgm_building_default"}),
    ("getClueFriendList", {}),
    ("getRecentVisitors", {}),
    ("getInfoShareVisitorsNum", {}),
    ("buyLabor", {"costAp": 1}),
    ("upgradeSpecialization", {"skillIndex": 0}),
    ("completeUpgradeSpecialization", {}),
    ("settleRecycleRoom", {}),
    ("boostRecycleRoom", {"roomSlotId": "slot_53", "costItemList": []}),
]


def post(action: str, body: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"{BASE}/building/{action}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "secret": TOKEN},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, {"error": error.read().decode(errors="replace")[:200]}
    except Exception as error:  # noqa: BLE001
        return 0, {"error": repr(error)}


def main() -> int:
    failed = []
    for action, body in CASES:
        status, payload = post(action, body)
        result = payload.get("result")
        error = payload.get("error") or ""
        print(f"{status:3} result={result!s:4} {action:30} {error}")
        if status >= 500 or status == 0:
            failed.append((action, status, error))
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} routes answered without 5xx")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
