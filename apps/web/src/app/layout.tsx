import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  title: "Daily Challenge | Small steps in maths",
  description:
    "Teacher-guided daily maths challenges for students in Classes 3–5.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
