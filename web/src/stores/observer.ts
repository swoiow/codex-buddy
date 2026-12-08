import { computed, ref } from "vue";
import { defineStore } from "pinia";
import type { EventRow } from "../types/operator";

export const useObserverStore = defineStore("observer", () => {
  const events = ref<EventRow[]>([]);
  const cursor = ref(0);
  const status = ref<
    | "idle"
    | "connecting"
    | "authenticating"
    | "connected"
    | "reconnecting"
    | "rejected"
    | "offline"
  >("idle");
  const detail = ref("");
  let credential = "";
  let generation = 0;
  let socket: WebSocket | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let failures = 0;
  let active = false;

  const sessions = computed(() => [
    ...new Set(events.value.map((row) => row.session_id)),
  ]);
  const hookTargets = computed(() => {
    const latest = new Map<string, EventRow>();
    for (const event of events.value)
      if (event.source === "hook") latest.set(event.session_id, event);
    return [...latest.values()].filter(
      (event) =>
        event.turn_id &&
        [
          "UserPromptSubmit",
          "PreToolUse",
          "PostToolUse",
          "SubagentStart",
          "SubagentStop",
          "PreModelRequest",
          "PostModelRequest",
        ].includes(event.kind),
    );
  });

  function closeSocket() {
    generation++;
    clearTimeout(timer);
    const old = socket;
    socket = undefined;
    old?.close();
  }
  function disconnect() {
    active = false;
    closeSocket();
    status.value = "idle";
    detail.value = "";
  }
  function clear() {
    disconnect();
    credential = "";
    events.value = [];
    cursor.value = 0;
  }
  function connect(token: string) {
    if (!token.trim()) return;
    disconnect();
    if (credential !== token) {
      events.value = [];
      cursor.value = 0;
    }
    credential = token;
    failures = 0;
    active = true;
    open();
  }
  function open() {
    if (!active || socket) return;
    const epoch = ++generation;
    status.value = "connecting";
    const ws = new WebSocket(
      (location.protocol === "https:" ? "wss:" : "ws:") +
        "//" +
        location.host +
        "/ws/v1/events",
    );
    socket = ws;
    const isCurrent = () => active && generation === epoch && socket === ws;
    ws.onopen = () => {
      if (!isCurrent()) return;
      status.value = "authenticating";
      ws.send(JSON.stringify({ token: credential, after: cursor.value }));
    };
    ws.onmessage = (message) => {
      if (!isCurrent()) return;
      try {
        const batch = JSON.parse(message.data) as { events: EventRow[] };
        if (!Array.isArray(batch.events))
          throw new Error("Invalid event batch");
        for (const row of batch.events) {
          if (
            !Number.isSafeInteger(row.seq) ||
            typeof row.session_id !== "string"
          )
            continue;
          if (row.seq > cursor.value) {
            events.value.push(row);
            cursor.value = row.seq;
          }
        }
        if (events.value.length > 5000)
          events.value.splice(0, events.value.length - 5000);
        status.value = "connected";
        detail.value = "";
        failures = 0;
      } catch {
        detail.value = "Invalid event response; stream stopped.";
        active = false;
        closeSocket();
        status.value = "offline";
      }
    };
    ws.onclose = (event) => {
      if (!isCurrent()) return;
      socket = undefined;
      if (event.code === 1008) {
        active = false;
        status.value = "rejected";
        detail.value = "Observer token or policy rejected.";
        return;
      }
      if (failures >= 5) {
        active = false;
        status.value = "offline";
        detail.value =
          "Connection unavailable. Check backend and Origin, then reconnect.";
        return;
      }
      failures++;
      status.value = "reconnecting";
      detail.value = "Retry " + failures + " of 5";
      timer = setTimeout(open, Math.min(1000 * 2 ** (failures - 1), 10000));
    };
  }

  return {
    events,
    cursor,
    status,
    detail,
    sessions,
    hookTargets,
    connect,
    disconnect,
    clear,
  };
});
