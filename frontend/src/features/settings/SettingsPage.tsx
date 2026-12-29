import { SourceHub } from "../dataSources/SourceHub";
import { ExternalLink, Power, Settings2 } from "lucide-react";
import type { ProviderProfile } from "../../types";
import { protocolLabel } from "../../uiLabels";
import { useI18n } from "../../i18n";

export function SettingsPage({ skipPrompt, onSkipPrompt, profile, connected, onOpen, onDisconnect }: {
  skipPrompt?: boolean;
  onSkipPrompt?: (skip:boolean)=>void;
  profile?: ProviderProfile;
  connected: boolean;
  onOpen: () => void;
  onDisconnect: () => void;
}) {
  const { locale, t } = useI18n();
  return (
    <div className="h-full overflow-y-auto p-4 sm:px-6 sm:py-5">
      <div className="mx-auto max-w-[1200px]">
        <h1 className="page-title">{t("settings.title")}</h1>
        <p className="page-caption">{t("settings.subtitle")}</p>
        <section className="page-panel mt-5 p-5">
          <div className="flex flex-wrap items-start gap-3">
            <div className="rounded-lg bg-zinc-100 p-2 text-zinc-700"><Settings2 size={18} /></div>
            <div className="min-w-0 flex-1 break-words">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-[15px] font-semibold">{profile?.name || t("settings.notConfigured")}</h2>
                <span className={`rounded px-2 py-1 text-[11px] ${connected ? "bg-emerald-50 text-emerald-700" : "bg-zinc-100 text-zinc-600"}`}>
                  {connected ? t("settings.connected") : t("settings.disconnected")}
                </span>
              </div>
              <p className="page-caption">{profile ? `${protocolLabel(profile.protocol, locale)} · ${t("settings.model", { model: profile.model || t("settings.unspecified") })}` : t("settings.providers")}</p>
              {profile?.notes && <p className="mt-3 text-xs leading-5 text-zinc-500">{profile.notes}</p>}
            </div>
            {profile?.website_url && <a href={profile.website_url} target="_blank" rel="noreferrer" aria-label={profile.name}
              className="icon-btn"><ExternalLink size={16} /></a>}
          </div>
          <div className="mt-4 flex flex-wrap gap-3">
            <button onClick={onOpen} className="primary-button">{profile ? t("settings.edit") : t("settings.addProvider")}</button>
            {connected && <button onClick={onDisconnect} className="secondary-button"><Power size={14} />{t("settings.disconnect")}</button>}
          </div>
        </section>
        <label className="my-5 flex items-center gap-2 text-sm text-zinc-700">
          <input type="checkbox" className="accent-zinc-900" checked={!skipPrompt} onChange={e => onSkipPrompt?.(!e.target.checked)} />
          {locale === "en-US" ? "Show prompt after running a quick tool" : "快捷工具完成后提示返回聊天"}
        </label>
        <SourceHub />
      </div>
    </div>
  );
}
