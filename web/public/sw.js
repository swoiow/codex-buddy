/* No offline API cache or credentials. Only the browser's Push channel. */
self.addEventListener("push", (event) => {
  let data;
  try {
    data = event.data?.json();
  } catch {
    data = null;
  }
  const bodies = {
    "interaction.opened": "Codex is waiting for your next instruction.",
    "interaction.closed": "The Codex interaction window closed.",
    PermissionRequest: "Codex requested permission. Check the local CLI.",
    Stop: "Codex reached Stop. Open Buddy for details.",
  };
  const body = Object.hasOwn(bodies, data?.kind) ? bodies[data.kind] : "Open Buddy for status.";
  event.waitUntil(self.registration.showNotification("Codex Buddy", {
    body,
    tag: typeof data?.tag === "string" ? data.tag.slice(0, 64) : "buddy",
    icon: "/buddy.svg",
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of windows) {
      if (new URL(client.url).origin === self.location.origin) return client.focus();
    }
    return self.clients.openWindow("/");
  })());
});
