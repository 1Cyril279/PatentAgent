import { LayoutGrid, Wrench } from "lucide-react";
import { SectionLinks } from "../workbench/SectionLinks";
import type { CapabilityDefinition, SearchCapabilityStatus, Tool } from "../../types";
import { CapabilityCards } from "./CapabilityCards";
import { QuickToolsPanel } from "../tools/QuickToolsPanel";
import { useI18n } from "../../i18n";

export function CapabilitiesPage({ capabilities, tools, searchStatus, loadingTool, isStreaming, onPrompt, onRun }: {
  capabilities: CapabilityDefinition[];
  tools: Tool[];
  searchStatus?: SearchCapabilityStatus;
  loadingTool: string | null;
  isStreaming: boolean;
  onPrompt: (prompt: string) => void;
  onRun: (tool: string, params?: Record<string, unknown>) => void;
}) {
  const { t, locale } = useI18n();
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[1200px] px-4 pt-4 sm:px-6 sm:pt-5">
        <div>
          <h1 className="page-title">{t("capabilities.title")}</h1>
          <p className="page-caption">{t("capabilities.subtitle")}</p>
        </div>
        <SectionLinks items={[
          { id: "quick-tools", label: t("quick.title"), icon: Wrench },
          { id: "prompt-library", label: locale === "en-US" ? "Capabilities" : "分析能力", icon: LayoutGrid },
        ]} />
        <div className="mt-5 grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(280px,360px)] lg:items-start">
          <div id="prompt-library" tabIndex={-1} className="scroll-mt-14 order-last min-w-0 lg:order-first">
            <CapabilityCards capabilities={capabilities} onPrompt={onPrompt} />
          </div>
          <div id="quick-tools" tabIndex={-1} className="scroll-mt-14 order-first min-w-0 lg:sticky lg:top-0 lg:order-last">
            <QuickToolsPanel
              className="flex w-full flex-col page-panel lg:max-h-[calc(100dvh-9rem)] lg:overflow-y-auto"
              tools={tools}
              isStreaming={isStreaming}
              loadingTool={loadingTool}
              searchStatus={searchStatus}
              onRun={onRun}
            />
          </div>
        </div>
        <div className="pb-5 md:pb-8" aria-hidden="true" />
      </div>
    </div>
  );
}
