"""Read-only, cycle-scoped playback for the internal UI executor."""
from io import BytesIO
from typing import Annotated

from fastapi import APIRouter, Path, Response
from PIL import Image

from . import cycle_events, node_output
from .storage import encode, one

MAX_IMAGE = 1024 * 1024
MAX_NODE = 64 * MAX_IMAGE
MAX_CYCLE = 256 * MAX_IMAGE
MAX_WORKSPACE = 1024 * MAX_IMAGE
MAX_FRAMES = 900
MAX_STEPS = 24

# Keep the usage counters small and separate from the BLOBs. The event cursor
# never carries image data, and the SSE reader never has to join either table.
SCHEMA = """
CREATE TABLE IF NOT EXISTS cycle_frame_nodes (
    cycle_id TEXT NOT NULL REFERENCES test_cycles(id) ON DELETE CASCADE,
    activity_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    live_count INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (cycle_id,activity_id)
);
CREATE TABLE IF NOT EXISTS cycle_frames (
    cycle_id TEXT NOT NULL,
    activity_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    jpeg BLOB NOT NULL,
    PRIMARY KEY (cycle_id,activity_id,position),
    FOREIGN KEY (cycle_id,activity_id) REFERENCES cycle_frame_nodes(cycle_id,activity_id) ON DELETE CASCADE
);
"""


def _image_note(db, cycle_id, used, jpeg, priority):
    if not jpeg:
        return "未取得当前画面，已保留步骤记录。"
    if len(jpeg) > MAX_IMAGE:
        return "单张截图超过 1 MiB，已保留步骤记录。"
    try:
        with Image.open(BytesIO(jpeg), formats=("JPEG",)) as image:
            if max(image.size) > 4096 or image.width * image.height > 12_000_000:
                return "画面尺寸超限，已保留步骤记录。"
            if not jpeg.endswith(b"\xff\xd9"):
                raise ValueError
            image.verify()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return "截图无效，已保留步骤记录。"

    # Preserve existing evidence. Reserve space for failed/inconclusive
    # assertions even when long waits have produced many ordinary frames.
    totals = one(db, """SELECT sum(size) AS workspace, sum(size) FILTER (WHERE cycle_id=?) AS cycle
                        FROM cycle_frame_nodes""", cycle_id)
    for size, limit, reserve in ((used, MAX_NODE, MAX_IMAGE), (totals["cycle"], MAX_CYCLE, 8 * MAX_IMAGE),
                                 (totals["workspace"], MAX_WORKSPACE, 32 * MAX_IMAGE)):
        if size + len(jpeg) > limit - (0 if priority else min(reserve, limit // 4)):
            return "截图容量不足，已保留步骤记录。"
    return ""


def append(db, cycle_id, run_id, activity_id, label, meta: dict, jpeg: bytes | None):
    """Commit an image and its reference together under the caller's write lock."""
    active = db.execute("""SELECT role,kind FROM cycle_output
        WHERE task_id=? AND run_id=? AND activity_id=? AND kind GLOB 'activity.*'
          AND kind!='activity.dependencies' ORDER BY seq DESC LIMIT 1""",
        (cycle_id, run_id, activity_id)).fetchone()
    if not active or active["role"] != "browser" or active["kind"] != "activity.started":
        return
    db.execute("""INSERT INTO cycle_frame_nodes(cycle_id,activity_id,run_id) VALUES (?,?,?)
                  ON CONFLICT(cycle_id,activity_id) DO NOTHING""", (cycle_id, activity_id, run_id))
    row = one(db, "SELECT * FROM cycle_frame_nodes WHERE cycle_id=? AND activity_id=?", cycle_id, activity_id)
    live = meta["phase"] == "live"
    if row["run_id"] != run_id or row["position"] >= MAX_FRAMES:
        return
    if live and row["live_count"] >= MAX_FRAMES - 2 * MAX_STEPS:
        return  # Reserve both boundaries of every step, including the final failure.

    index = row["position"] + 1
    note = _image_note(db, cycle_id, row["size"], jpeg, meta["result"] in ("failed", "unverified"))
    if not note:
        db.execute("INSERT INTO cycle_frames VALUES(?,?,?,?)", (cycle_id, activity_id, index, jpeg))
    db.execute("""UPDATE cycle_frame_nodes SET position=?,live_count=live_count+?,size=size+?
                  WHERE cycle_id=? AND activity_id=?""",
               (index, int(live), 0 if note else len(jpeg), cycle_id, activity_id))

    safe = node_output.Recorder("", None).safe
    action = safe(meta["action"])[:300]
    detail = dict(id=activity_id, index=index, source="playwright", step=meta["step"], phase=meta["phase"],
                  action=action, assertion=safe(meta["assertion"])[:500], result=meta["result"], has_image=not note)
    if note:
        detail["image_note"] = note
    return cycle_events.append(db, cycle_id, run_id, activity_id=activity_id, parent_activity_id=run_id,
                               role="browser", label=safe(label), kind="browser.frame", text=action,
                               detail=encode(detail))


def router(ws):
    api = APIRouter(prefix="/local/v1/cycles")

    @api.get("/{cycle_id}/browser/{activity_id}/frames/{index}")
    def frame(cycle_id: str, activity_id: str, index: Annotated[int, Path(ge=1, le=MAX_FRAMES)]):
        with ws.transaction() as db:
            image = one(db, "SELECT jpeg FROM cycle_frames WHERE cycle_id=? AND activity_id=? AND position=?",
                        cycle_id, activity_id, index)["jpeg"]
        return Response(image, media_type="image/jpeg")

    return api
