import { Button } from "@/components/ui/button";

type DashboardNoticeProps = {
  children: React.ReactNode;
  action?: {
    href: string;
    label: string;
  };
};

export function DashboardNotice({ children, action }: DashboardNoticeProps) {
  return (
    <div className="max-w-xl">
      <p>{children}</p>
      {action ? (
        <Button asChild className="mt-5 h-11 px-4">
          <a href={action.href}>{action.label}</a>
        </Button>
      ) : null}
    </div>
  );
}
