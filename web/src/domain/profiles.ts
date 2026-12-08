import type { TeamContent } from "../types/operator";

/** Copy only reusable structure; no allocation or plan identity is inherited. */
export function instantiateTeam(content: TeamContent): TeamContent {
  const roles = new Map(
    content.roles.map((item) => [item.id, crypto.randomUUID()]),
  );
  const agents = new Map(
    content.agents.map((item) => [item.id, crypto.randomUUID()]),
  );
  const stages = new Map(
    content.assignments.map((item) => [item.id, crypto.randomUUID()]),
  );
  return {
    roles: content.roles.map((item) => ({ ...item, id: roles.get(item.id)! })),
    agents: content.agents.map((item) => ({
      id: agents.get(item.id)!,
      role_id: roles.get(item.role_id)!,
    })),
    assignments: content.assignments.map((item) => ({
      ...item,
      id: stages.get(item.id)!,
      agent_id: agents.get(item.agent_id)!,
      acceptance: [...item.acceptance],
      depends_on: item.depends_on.map((dep) => stages.get(dep)!),
    })),
  };
}
