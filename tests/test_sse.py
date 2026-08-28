from app.models import RunEvent
from app.sse import decode_sse, encode_sse


def test_sse_round_trip_preserves_event_identity_and_payload():
    event = RunEvent(run_id="run_1", seq=7, type="tool.completed", data={"ok": True})

    decoded = decode_sse(encode_sse(event))

    assert decoded == event

