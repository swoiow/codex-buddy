import { ref } from "vue";
import { defineStore } from "pinia";
import { describeError } from "../api/client";
import { t } from "../i18n";
import { useOperatorStore } from "./operator";
import type { ConversationEntry, Job } from "../types/operator";

interface ConversationWindow {
  entries: ConversationEntry[];
  cursor: string | null;
  captureText: boolean;
}

export const useConversationStore = defineStore("conversations", () => {
  const operator = useOperatorStore();
  const sessionId = ref("");
  const entries = ref<ConversationEntry[]>([]);
  const cursor = ref<string | null>(null);
  const captureText = ref(false);
  const loading = ref(false);
  const error = ref("");
  const scrollPositions = new Map<string, number>();
  const windows = new Map<string, ConversationWindow>();
  let request: AbortController | undefined;
  let generation = 0;

  function stop(): void {
    generation++;
    request?.abort();
    request = undefined;
    loading.value = false;
  }
  function clear(): void {
    stop();
    sessionId.value = "";
    entries.value = [];
    cursor.value = null;
    captureText.value = false;
    error.value = "";
    scrollPositions.clear();
    windows.clear();
  }
  function select(id: string): void {
    if (id === sessionId.value) return;
    stop();
    if (sessionId.value)
      windows.set(sessionId.value, {
        entries: entries.value,
        cursor: cursor.value,
        captureText: captureText.value,
      });
    const saved = windows.get(id);
    sessionId.value = id;
    entries.value = saved?.entries ?? [];
    cursor.value = saved?.cursor ?? null;
    error.value = "";
    captureText.value = saved?.captureText ?? false;
  }
  function rememberScroll(id: string, top: number): void {
    scrollPositions.set(id, top);
  }
  function restoreScroll(id: string): number | undefined {
    return scrollPositions.get(id);
  }
  function updateJob(job: Job): void {
    stop();
    entries.value = entries.value.map((entry) =>
      entry.job.id === job.id && entry.job.session === job.session
        ? { ...entry, job, runtime: entry.job.turn === job.turn ? entry.runtime : null }
        : entry,
    );
  }
  /** Refresh the newest window, walking backwards until it meets the cached window. */
  async function load(older = false): Promise<void> {
    if (loading.value || !sessionId.value || operator.status !== "ready") return;
    if (older && !cursor.value) return;
    const id = sessionId.value;
    const current = generation;
    const controller = new AbortController();
    request = controller;
    loading.value = true;
    error.value = "";
    try {
      const previous = entries.value;
      const known = new Set(previous.map((entry) => entry.job.id));
      const collected: ConversationEntry[] = [];
      let next = older ? cursor.value : null;
      let page;
      const seen = new Set<string>();
      do {
        page = await operator.readConversationHistory(id, next ?? undefined, controller.signal);
        if (!page || current !== generation) return;
        collected.push(...page.entries);
        next = page.next_cursor;
        if (older || !previous.length || page.entries.some((entry) => known.has(entry.job.id)))
          break;
        if (next && seen.has(next))
          throw new Error(t("stores.conversations.repeatedHistoryCursor"));
        if (next) seen.add(next);
      } while (next);
      if (current !== generation || !page) return;
      const merged = new Map(previous.map((entry) => [entry.job.id, entry]));
      for (const entry of collected) merged.set(entry.job.id, entry);
      entries.value = [...merged.values()].sort(
        (a, b) => a.job.created.localeCompare(b.job.created) || a.job.id.localeCompare(b.job.id),
      );
      if (older || !previous.length) cursor.value = next;
      captureText.value = page.capture_text;
    } catch (cause) {
      if (!controller.signal.aborted && current === generation) error.value = describeError(cause);
    } finally {
      if (current === generation) {
        loading.value = false;
        request = undefined;
      }
    }
  }
  return {
    sessionId,
    entries,
    cursor,
    captureText,
    loading,
    error,
    select,
    load,
    stop,
    clear,
    rememberScroll,
    restoreScroll,
    updateJob,
  };
});
