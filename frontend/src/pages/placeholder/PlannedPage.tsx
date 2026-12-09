import { ExternalLink } from "lucide-react";
import { PageBody, PageHeader } from "@/components/layout/PageHeader";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

export interface PlannedPageProps {
  title: string;
  description: string;
  phase: string;
  endpoints: string[];
  labTab?: string;
}

// A page whose phase has not been built yet. It says so plainly and names the real endpoints it will use;
// it shows no sample numbers.
export function PlannedPage({ title, description, phase, endpoints, labTab }: PlannedPageProps) {
  return (
    <>
      <PageHeader title={title} description={description} />
      <PageBody>
        <Card>
          <CardContent className="py-8">
            <div className="mx-auto max-w-xl text-center">
              <Badge tone="accent">{phase}</Badge>
              <h2 className="mt-3 text-base font-semibold">This page is being built</h2>
              <p className="mt-1.5 text-[13px] text-muted">It will read and act on these gateway endpoints:</p>
              <ul className="mt-3 space-y-1">
                {endpoints.map((e) => (
                  <li key={e}>
                    <code className="font-mono text-xs text-muted">{e}</code>
                  </li>
                ))}
              </ul>
              {labTab ? (
                <div className="mt-6">
                  <Button asChild variant="secondary" size="sm" className="h-auto max-w-full whitespace-normal py-2 text-center">
                    <a href="/lab">
                      Open the {labTab} tab in the current Security Lab <ExternalLink />
                    </a>
                  </Button>
                </div>
              ) : null}
            </div>
          </CardContent>
        </Card>
      </PageBody>
    </>
  );
}
