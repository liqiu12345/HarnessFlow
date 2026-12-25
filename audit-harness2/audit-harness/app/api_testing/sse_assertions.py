import json


class SseAssertionEngine:
    def assert_sse(
        self,
        response_text: str,
        expected: list[str] | None = None,
    ) -> tuple[list[dict], list[str]]:
        events = self._parse(response_text)
        if expected is None:
            return events, self._legacy_failures(events)
        return events, self._order_failures(events, expected)

    def _parse(self, response_text: str) -> list[dict]:
        events: list[dict] = []
        for line in response_text.splitlines():
            if not line.startswith("data:"):
                continue
            raw_data = line[5:].strip()
            if not raw_data:
                continue
            if raw_data == "[DONE]":
                events.append({"type": "done_marker"})
                continue
            try:
                payload = json.loads(raw_data)
            except json.JSONDecodeError:
                events.append({"type": "text", "data": raw_data[:1000]})
                continue
            if isinstance(payload, dict):
                events.append(payload)
            else:
                events.append({"type": "data", "data": payload})
        return events

    def _legacy_failures(self, events: list[dict]) -> list[str]:
        failures: list[str] = []
        terminal_seen = False
        for event in events:
            event_type = str(event.get("type", "")).lower()
            if event_type == "error":
                failures.append(
                    "SSE error event: "
                    f"{event.get('message') or event.get('content') or event}"
                )
            elif event_type in {"done", "done_marker"}:
                terminal_seen = True
        if not events:
            failures.append("response contains no SSE data events")
        elif not terminal_seen:
            failures.append("SSE stream did not contain a done event or [DONE] marker")
        return failures

    def _order_failures(self, events: list[dict], expected: list[str]) -> list[str]:
        if not events:
            return ["response contains no SSE data events"]
        actual = [self._sequence_type(event) for event in events]
        failures: list[str] = []
        if actual != expected:
            failures.append(f"SSE event order: expected {expected}, got {actual}")
        if "error" not in expected and "error" in actual:
            failures.append("unexpected SSE error event")
        return failures

    @staticmethod
    def _sequence_type(event: dict) -> str:
        event_type = str(event.get("type", "")).lower()
        if event_type == "done_marker":
            return "done"
        return event_type
