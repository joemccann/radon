import WorkspaceShell from "@/components/WorkspaceShell";
import { routeMetadata } from "@/lib/pageTitle";

export const metadata = routeMetadata("/regime/margin-roc");

export default function RegimeMarginRocPage() {
  return <WorkspaceShell section="regime" />;
}
