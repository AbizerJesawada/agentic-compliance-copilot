"use client";

import { Page, PageHeader, ErrorBanner, buttonPrimary } from "@/components/ui";

export default function ErrorPage({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return <Page width="reading">
    <PageHeader title="This page could not be displayed" description="Your session may still be active. Try again, or return to another page using navigation." />
    <ErrorBanner>Something went wrong. No sensitive error details are displayed.</ErrorBanner>
    <button type="button" className={buttonPrimary} onClick={reset}>Try again</button>
  </Page>;
}
