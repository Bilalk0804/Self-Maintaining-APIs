import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { ImpactRow } from "@/lib/api";

const severityClass: Record<string, string> = {
  breaking: "text-breaking",
  deadline: "text-deadline",
  behavioral: "text-behavioral",
  deprecating: "text-deprecating",
};

export function ImpactTable({ rows }: { rows: ImpactRow[] }) {
  return (
    <Table className="text-base">
      <TableCaption className="text-left">
        Ordered by days remaining, then severity, then title.
      </TableCaption>
      <TableHeader>
        <TableRow>
          <TableHead scope="col">Deadline</TableHead>
          <TableHead scope="col">Title</TableHead>
          <TableHead scope="col">Severity</TableHead>
          <TableHead scope="col">Provider</TableHead>
          <TableHead scope="col">Change</TableHead>
          <TableHead scope="col" className="text-right">
            Repos
          </TableHead>
          <TableHead scope="col" className="text-right">
            Open findings
          </TableHead>
          <TableHead scope="col" className="text-right">
            Confidence
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row) => (
          <TableRow key={row.change_id}>
            <TableCell>
              <p className="font-medium tabular-nums">{deadlineLabel(row.days_remaining)}</p>
              {row.deadline_on ? (
                <p className="text-sm text-muted-foreground">{row.deadline_on}</p>
              ) : null}
            </TableCell>
            <TableCell className="max-w-md whitespace-normal">{row.title}</TableCell>
            <TableCell className={severityClass[row.severity] ?? "text-foreground"}>
              {label(row.severity)}
            </TableCell>
            <TableCell>{row.provider}</TableCell>
            <TableCell className="font-mono text-sm">{row.change_type}</TableCell>
            <TableCell className="text-right tabular-nums">{row.repos_affected}</TableCell>
            <TableCell className="text-right tabular-nums">{row.findings_open}</TableCell>
            <TableCell className="text-right font-mono text-sm tabular-nums">
              {row.best_confidence === null ? "n/a" : row.best_confidence.toFixed(3)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function deadlineLabel(daysRemaining: number | null): string {
  if (daysRemaining === null) {
    return "No deadline";
  }
  if (daysRemaining < 0) {
    const days = Math.abs(daysRemaining);
    return days === 1 ? "1 day overdue" : `${days} days overdue`;
  }
  if (daysRemaining === 0) {
    return "Today";
  }
  return daysRemaining === 1 ? "1 day" : `${daysRemaining} days`;
}

function label(value: string): string {
  if (value.length === 0) {
    return value;
  }
  return value.charAt(0).toUpperCase() + value.slice(1);
}
