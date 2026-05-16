import "./globals.css";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Ascendo Mastersheet Filter",
  description: "Internal tool — extract MQLs from the Industry Mastersheet",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
