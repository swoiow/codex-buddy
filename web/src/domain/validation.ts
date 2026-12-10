import type { RoleSpec, StageAssignment } from "../types/operator";

/** Count authored characters using the server's Unicode code-point budget. */
export function textLength(value: string): number {
  return Array.from(value).length;
}

export function requiredTextError(value: string, label: string, limit: number): string {
  const length = textLength(value.trim());
  if (!length) return label + " is required.";
  return length > limit ? label + " must be at most " + limit + " characters." : "";
}

export function acceptanceLines(value: string): string[] {
  return value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function acceptanceError(value: string): string {
  const lines = acceptanceLines(value);
  if (!lines.length) return "Add at least one acceptance criterion.";
  if (lines.length > 12) return "Use at most 12 acceptance criteria, one per line.";
  const longLine = lines.findIndex((line) => textLength(line) > 1000);
  return longLine < 0 ? "" : "Criterion " + (longLine + 1) + " exceeds 1000 characters.";
}

/** Match AgentContext.render so individually valid fields cannot exceed its total budget. */
export function assignmentContextLength(
  role: Pick<RoleSpec, "name" | "base_prompt">,
  objective: string,
  assignment: Pick<StageAssignment, "stage" | "task">,
  acceptance: string[],
): number {
  return textLength(
    "Role: " +
      role.name.trim() +
      "\n" +
      "Base responsibility:\n" +
      role.base_prompt.trim() +
      "\n\n" +
      "Shared task objective:\n" +
      objective.trim() +
      "\n\n" +
      "Stage: " +
      assignment.stage.trim() +
      "\n" +
      "Stage assignment:\n" +
      assignment.task.trim() +
      "\n\n" +
      "Acceptance criteria:\n" +
      acceptance.map((line) => "- " + line).join("\n"),
  );
}

export function operatorBlockReason(operator: {
  canMutate: boolean;
  status: string;
  busy: boolean;
  uncertain: string;
}): string {
  if (operator.canMutate) return "";
  if (operator.uncertain) return "Inspect the unconfirmed delivery before sending another command.";
  if (operator.busy) return "A command is being submitted. Your draft is retained.";
  if (operator.status === "locked") return "Unlock the operator before sending commands.";
  return "Reconnect to a write-enabled backend before sending commands. Your draft is retained.";
}
