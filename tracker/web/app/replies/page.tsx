"use client";

import ContactsTable from "@/components/ContactsTable";

export default function RepliesPage() {
  return (
    <>
      <p className="muted" style={{ marginTop: 0 }}>
        Everyone who wrote back (auto replies included), newest first.
      </p>
      <ContactsTable fixedView="replies" />
    </>
  );
}
