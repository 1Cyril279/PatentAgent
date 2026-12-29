import type { LucideIcon } from "lucide-react";
import { useI18n } from "../../i18n";

type Destination = { id: string; label: string; icon: LucideIcon };

export function SectionLinks({ items }: { items: Destination[] }) {
  const { locale } = useI18n();
  function jump(id: string) {
    const target = document.getElementById(id);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "start" });
  }
  return <nav className="sticky top-0 z-30 flex gap-1 overflow-x-auto border-b border-zinc-200 bg-white py-1.5 lg:hidden"
    aria-label={locale === "en-US" ? "On this page" : "页内导航"}>
    {items.map(({ id, label, icon: Icon }) => <button key={id} aria-controls={id} onClick={() => jump(id)}
      className="view-mode shrink-0 bg-zinc-50">
      <Icon size={15} />{label}
    </button>)}
  </nav>;
}
