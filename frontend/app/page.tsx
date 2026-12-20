import type { Metadata } from "next";

import { HomeLanding } from "@/components/landing/HomeLanding";

export const metadata: Metadata = {
  title: "Upstream API changes · Radius",
  description:
    "Radius watches upstream API specs, finds the lines they break in your repositories, and proposes a verified patch.",
};

export default function Home() {
  return <HomeLanding />;
}
