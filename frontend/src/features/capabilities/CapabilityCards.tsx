import { ArrowUpRight, Activity, Network, Route, Search, Sparkles, Target } from "lucide-react";
import type { CapabilityDefinition } from "../../types";
import { useI18n, type TranslationKey } from "../../i18n";

const ICONS = { search: Search, chart: Activity, sparkles: Sparkles, network: Network, route: Route, target: Target };

const CAPABILITY_KEYS: Record<string, { name: TranslationKey; description: TranslationKey; prompts: TranslationKey[] }> = {
  patent_search: {
    name: "capability.patent_search.name", description: "capability.patent_search.description",
    prompts: ["capability.patent_search.prompt.0", "capability.patent_search.prompt.1"],
  },
  technology_landscape: {
    name: "capability.technology_landscape.name", description: "capability.technology_landscape.description",
    prompts: ["capability.technology_landscape.prompt.0", "capability.technology_landscape.prompt.1"],
  },
  technology_topics: {
    name: "capability.technology_topics.name", description: "capability.technology_topics.description",
    prompts: ["capability.technology_topics.prompt.0", "capability.technology_topics.prompt.1"],
  },
  competition: {
    name: "capability.competition.name", description: "capability.competition.description",
    prompts: ["capability.competition.prompt.0", "capability.competition.prompt.1"],
  },
  technology_roadmap: {
    name: "capability.technology_roadmap.name", description: "capability.technology_roadmap.description",
    prompts: ["capability.technology_roadmap.prompt.0", "capability.technology_roadmap.prompt.1"],
  },
  value_opportunity: {
    name: "capability.value_opportunity.name", description: "capability.value_opportunity.description",
    prompts: ["capability.value_opportunity.prompt.0", "capability.value_opportunity.prompt.1"],
  },
  citation_family: {
    name: "capability.citation_family.name", description: "capability.citation_family.description",
    prompts: ["capability.citation_family.prompt.0", "capability.citation_family.prompt.1"],
  },
  search_monitor: {
    name: "capability.search_monitor.name", description: "capability.search_monitor.description",
    prompts: ["capability.search_monitor.prompt.0", "capability.search_monitor.prompt.1"],
  },
  legal_claims: {
    name: "capability.legal_claims.name", description: "capability.legal_claims.description",
    prompts: ["capability.legal_claims.prompt.0", "capability.legal_claims.prompt.1"],
  },
};

export function CapabilityCards({ capabilities, onPrompt, compact = false, list = false }: {
  capabilities: CapabilityDefinition[];
  onPrompt: (prompt: string) => void;
  compact?: boolean;
  list?: boolean;
}) {
  const { t } = useI18n();
  return (
    <div className={compact ? "grid grid-cols-1 gap-1.5" : "grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2 2xl:grid-cols-3"}>
      {capabilities.map(item => {
        const Icon = ICONS[item.icon as keyof typeof ICONS] || Sparkles;
        const translation = CAPABILITY_KEYS[item.id];
        const tone = item.availability === "available"
          ? "bg-emerald-50 text-emerald-700"
          : item.availability === "partial"
            ? "bg-amber-50 text-amber-700"
            : "bg-slate-100 text-slate-500";
        const reasons = item.tools.filter(tool => !tool.available).map(tool => tool.reason).filter(Boolean);
        const partialHint = compact && item.availability === "partial"
          ? [t("capability.partial"), ...reasons].join(" · ") : undefined;
        return (
          <article key={item.id} className={`min-w-0 rounded-xl border border-zinc-200 bg-white ${compact ? "px-3 pb-1.5 pt-2" : "p-3"} ${list ? "sm:grid sm:grid-cols-2 sm:items-center sm:gap-4" : ""}`}>
            <div>
              <div className="flex items-center justify-between gap-2 text-zinc-500">
                <Icon size={16} />
                <span title={partialHint} className={`rounded px-1.5 py-0.5 text-[11px] ${tone}`}>
                  {t("capability.available", { available: item.available_tool_count, total: item.tool_count })}
                  {partialHint && <span className="sr-only"> · {partialHint}</span>}
                </span>
              </div>
              <h4 className="mt-1 break-words text-[15px] font-semibold text-zinc-900">{translation ? t(translation.name) : item.name}</h4>
              {!compact && <p className="mt-1 break-words text-xs leading-5 text-zinc-600">{translation ? t(translation.description) : item.description}</p>}
              {item.availability !== "available" && !partialHint && (
                <p className="mt-1 truncate text-[11px] text-amber-700" title={reasons.join("；")}>
                  {item.availability === "partial" ? t("capability.partial") : t("capability.unavailable")}
                </p>
              )}
            </div>
            <div className={`mt-2 border-t border-zinc-100 ${list ? "sm:mt-0 sm:border-t-0 sm:pt-0" : ""}`}>
              {item.prompts.slice(0, compact ? 1 : 2).map((prompt, index) => {
                const displayPrompt = translation?.prompts[index] ? t(translation.prompts[index]) : prompt;
                return <button key={prompt} onClick={() => onPrompt(displayPrompt)}
                  className="flex w-full items-center justify-between gap-2 rounded-md px-0.5 py-1.5 text-left text-xs leading-5 text-zinc-600 hover:bg-zinc-100 hover:text-black"
                  title={displayPrompt}>
                  <span className="break-words">{displayPrompt}</span><ArrowUpRight className="shrink-0" size={14} />
                </button>;
              })}
            </div>
          </article>
        );
      })}
    </div>
  );
}
