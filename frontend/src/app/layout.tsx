import type { Metadata } from "next";
import "./globals.css";
import { Navbar } from "@/components/Navbar";

export const metadata: Metadata = {
  title: "Mahi Assistant — Command Center",
  description:
    "Local-first proactive personal assistant for academic schedule, habits, unified inbox, skill progression, and remote job radar.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark h-full antialiased">
      <body className="min-h-full flex flex-col bg-[#0F1420] text-slate-100 selection:bg-cyan-500/30 selection:text-cyan-100">
        <Navbar />
        <main className="mx-auto w-full max-w-[1600px] flex-1 px-4 py-5 sm:px-6">
          {children}
        </main>
      </body>
    </html>
  );
}
