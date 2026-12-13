import type { RoleSpec, StageAssignment } from "../types/operator";
import { t } from "../i18n";

/** Count authored characters using the server's Unicode code-point budget. */
export function textLength(value: string): number {
  return Array.from(value).length;
}

export function requiredTextError(value: string, label: string, limit: number): string {
  const length = textLength(value.trim());
  if (!length) return t("validation.required", { label });
  return length > limit ? t("validation.maxLength", { label, limit }) : "";
}

export function acceptanceLines(value: string): string[] {
  return value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function acceptanceError(value: string): string {
  const lines = acceptanceLines(value);
  if (!lines.length) return t("validation.acceptanceRequired");
  if (lines.length > 12) return t("validation.acceptanceTooMany");
  const longLine = lines.findIndex((line) => textLength(line) > 1000);
  return longLine < 0 ? "" : t("validation.acceptanceTooLong", { index: longLine + 1 });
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
  if (operator.uncertain) return t("validation.blockUncertain");
  if (operator.busy) return t("validation.blockBusy");
  if (operator.status === "locked") return t("validation.blockLocked");
  return t("validation.blockReconnect");
}
