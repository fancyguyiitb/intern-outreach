import type { Metadata } from "next";
import Providers from "@/components/Providers";
import Shell from "@/components/Shell";
import "./globals.css";

export const metadata: Metadata = { title: "Outreach Tracker" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Providers>
          <Shell>{children}</Shell>
        </Providers>
      </body>
    </html>
  );
}
