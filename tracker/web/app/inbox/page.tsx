"use client";

import ContactsTable from "@/components/ContactsTable";

export default function InboxPage() {
  return (
    <>
      <p className="muted" style={{ marginTop: 0 }}>
        Replies the AI thinks deserve an answer from you. Open one to read the thread, edit the drafted reply and send it.
        Mark it handled when you are done.
      </p>
      <ContactsTable fixedView="needs_action" />
    </>
  );
}
