/* No offline API cache or credentials. Only the browser's Push channel. */
self.addEventListener("push", (event) => {
  let data;
  try {
    data = event.data?.json();
  } catch {
    data = null;
  }
  const body = typeof data?.body === "string" && data.body.length <= 256
    ? data.body
    : "Open Buddy for status.";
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
      if (new URL(client.url).origin === self.location.origin) {
        await client.focus();
        client.postMessage({ type: "buddy.notification" });
        return;
      }
    }
    return self.clients.openWindow("/");
  })());
});
