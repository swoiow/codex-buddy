import type { Job, JobState, Role, ThreadSnapshot } from "../types/operator";

export const roleLabel: Record<Role, string> = {
  operator: "Operator",
  architect: "Architect",
  analyst: "Analyst",
  backend: "Backend",
  frontend: "Frontend",
  auditor: "Auditor",
};
export function assignmentOf(
  job: Job,
): { role_name: string; stage: string; agent_id: string } | null {
  try {
    const value = JSON.parse(job.assignment || "null");
    return value &&
      typeof value.role_name === "string" &&
      typeof value.stage === "string" &&
      typeof value.agent_id === "string"
      ? value
      : null;
  } catch {
    return null;
  }
}
export function jobRoleLabel(job: Job) {
  const assignment = assignmentOf(job);
  return job.kind === "planner"
    ? "Planning (proposal only)"
    : job.kind === "summary"
      ? "Summary"
      : job.kind === "superseded"
        ? "Superseded"
        : assignment
          ? assignment.role_name + " · " + assignment.stage
          : roleLabel[job.role];
}
export function titleOf(job: Job) {
  return job.prompt.trim().split(/\r?\n/, 1)[0].slice(0, 110) || roleLabel[job.role];
}
export function shortId(id: string) {
  return id.length > 16 ? id.slice(0, 8) + "…" + id.slice(-5) : id;
}
export function threadLabel(id: string, snapshot: ThreadSnapshot | null) {
  const role = Object.entries(snapshot?.role_threads ?? {}).find(
    ([, thread]) => thread === id,
  )?.[0];
  const label = role
    ? roleLabel[role as Role]
    : snapshot?.default_thread === id
      ? "Primary thread"
      : "Owned thread";
  return label + " · " + shortId(id);
}
export function dependenciesOf(job: Job): string[] {
  try {
    const result: unknown = JSON.parse(job.dependencies);
    return Array.isArray(result)
      ? result.filter((item): item is string => typeof item === "string")
      : [];
  } catch {
    return [];
  }
}
export function displayJobState(job: Job): JobState | "completed" {
  return job.state === "accepted" && job.completion_policy === "runtime_completed"
    ? "completed"
    : job.state;
}
export function stateOf(jobs: Job[]): JobState | "mixed" | "completed" {
  for (const state of ["uncertain", "verifying", "running", "dispatching", "queued"] as const) {
    if (jobs.some((job) => job.state === state)) return state;
  }
  if (jobs.every((job) => job.state === "accepted"))
    return jobs.some((job) => job.completion_policy === "runtime_completed")
      ? "completed"
      : "accepted";
  if (jobs.every((job) => job.state === "cancelled")) return "cancelled";
  if (jobs.some((job) => job.state === "accepted")) return "mixed";
  if (jobs.some((job) => job.state === "failed")) return "failed";
  return "mixed";
}
export function formatTime(value: string) {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : value;
}
