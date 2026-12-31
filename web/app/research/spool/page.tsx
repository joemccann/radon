import WorkspaceShell from "@/components/WorkspaceShell";
import { routeMetadata } from "@/lib/pageTitle";

export const metadata = routeMetadata("/research/spool");

export const dynamic = "force-dynamic";

export default function SpoolEvalPage() {
  return <WorkspaceShell section="spool" />;
}
