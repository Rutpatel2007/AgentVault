import { Link } from "react-router";
import { PageBody } from "@/components/layout/PageHeader";
import { EmptyState } from "@/components/feedback/states";
import { Button } from "@/components/ui/button";

export function NotFoundPage() {
  return (
    <PageBody>
      <EmptyState
        title="Page not found"
        action={
          <Button asChild size="sm">
            <Link to="/dashboard">Go to Overview</Link>
          </Button>
        }
      >
        This address is not part of the console.
      </EmptyState>
    </PageBody>
  );
}
