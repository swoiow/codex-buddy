<script setup lang="ts">
import type { ThreadState } from "../types/operator";
defineProps<{ thread?: ThreadState }>();
</script>

<template>
  <p
    v-if="thread?.permission_provenance_requested"
    class="help break-all"
    data-testid="native-permission-profile"
  >
    {{
      thread.native_permission_profile
        ? $t("conversations.controls.permissionProfile", {
            profile: thread.native_permission_profile.id,
          })
        : $t("conversations.controls.permissionUnknown")
    }}
    <template v-if="thread.native_permission_profile?.extends">
      ·
      {{
        $t("conversations.controls.permissionParent", {
          parent: thread.native_permission_profile.extends,
        })
      }}
    </template>
  </p>
</template>
