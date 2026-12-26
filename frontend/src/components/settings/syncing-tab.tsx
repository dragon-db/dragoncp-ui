import { toast } from "sonner";
import {
  IconArchive,
  IconArrowDown,
  IconArrowRight,
  IconBrandNetflix,
  IconClockHour4,
  IconDeviceTv,
  IconMovie,
} from "@tabler/icons-react";
import { Link } from "@tanstack/react-router";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { SectionCard } from "@/components/layout/section-card";
import { useRetentionRule } from "@/hooks/useBackups";
import { cn } from "@/lib/utils";
import { useUpdateWebhookSettings, useWebhookSettings } from "@/hooks/useWebhooks";
import { errorText } from "@/lib/api-error";
import {
  EnvNote,
  EnvValue,
  NumberSetting,
  SettingList,
  SettingRow,
  ToneIcon,
} from "./settings-bits";
import { useSettingMap } from "./settings-model";

type AutoSyncKey = "auto_sync_movies" | "auto_sync_series" | "auto_sync_anime";

/** The three libraries, in the order and with the icons the sidebar uses. */
const LIBRARIES = [
  {
    id: "movies",
    label: "Movies",
    icon: IconMovie,
    autoSync: "auto_sync_movies" as AutoSyncKey,
    on: "a film syncs as soon as Radarr imports it.",
    remote: "MOVIE_PATH",
    local: "MOVIE_DEST_PATH",
  },
  {
    id: "tvshows",
    label: "TV shows",
    icon: IconDeviceTv,
    autoSync: "auto_sync_series" as AutoSyncKey,
    on: "a season syncs once Sonarr has nothing more on the way for it.",
    remote: "TVSHOW_PATH",
    local: "TVSHOW_DEST_PATH",
  },
  {
    id: "anime",
    label: "Anime",
    icon: IconBrandNetflix,
    autoSync: "auto_sync_anime" as AutoSyncKey,
    on: "a season syncs once Sonarr has nothing more on the way for it.",
    remote: "ANIME_PATH",
    local: "ANIME_DEST_PATH",
  },
];

const OFF = "Off: imports wait on the Webhooks page until you press Sync.";

function AutoSyncSection() {
  const settingsQuery = useWebhookSettings();
  const update = useUpdateWebhookSettings();
  const settings = settingsQuery.data?.settings;
  const { map } = useSettingMap();
  const wait = map.get("SERIES_ANIME_SYNC_WAIT_TIME");

  const set = async (key: AutoSyncKey, label: string, next: boolean) => {
    try {
      await update.mutateAsync({ [key]: next });
      toast.success(next ? `${label} sync by themselves` : `${label} wait for you to press Sync`);
    } catch (error) {
      toast.error(errorText(error, `Could not change auto-sync for ${label.toLowerCase()}`));
    }
  };

  return (
    <SectionCard
      label="Automatic sync"
      description="What happens when Sonarr or Radarr reports an import. Auto-sync on the Webhooks page changes the same switches."
    >
      {settingsQuery.isError ? (
        <p className="px-4 py-4 text-[13px] text-rose-300">
          Could not read the auto-sync settings. Reload once the backend answers.
        </p>
      ) : (
        <SettingList>
          {LIBRARIES.map((library) => {
            const on = Boolean(settings?.[library.autoSync]);
            const id = `auto-sync-${library.id}`;
            return (
              <SettingRow
                key={library.id}
                inline
                label={library.label}
                htmlFor={id}
                icon={<ToneIcon icon={library.icon} tone={on ? "brand" : "muted"} />}
                description={on ? `On: ${library.on}` : OFF}
              >
                <Switch
                  id={id}
                  checked={on}
                  disabled={!settings || update.isPending}
                  onCheckedChange={(next) => set(library.autoSync, library.label, next)}
                />
              </SettingRow>
            );
          })}
          <SettingRow
            label="Fallback wait"
            htmlFor="fallback-wait"
            icon={<ToneIcon icon={IconClockHour4} tone="muted" />}
            description="Only used when Sonarr can't be asked: how long a season waits for more episodes before it syncs, up to 15 minutes in all."
          >
            <NumberSetting
              id="fallback-wait"
              value={settings?.series_anime_sync_wait_time ?? (wait?.value as number | undefined)}
              unit="seconds"
              min={wait?.minimum ?? 30}
              max={wait?.maximum ?? 900}
              disabled={!settings || update.isPending}
              onSave={async (next) => {
                try {
                  await update.mutateAsync({ series_anime_sync_wait_time: next });
                  toast.success(`Fallback wait is ${next} seconds`);
                  return true;
                } catch (error) {
                  toast.error(errorText(error, "Could not save the fallback wait"));
                  return false;
                }
              }}
            />
          </SettingRow>
        </SettingList>
      )}
    </SectionCard>
  );
}

/**
 * Where each library is copied from and to. Shown as a pair with the direction
 * of the copy between them, because that pair is what a library is here.
 */
function FoldersSection() {
  const { map } = useSettingMap();
  return (
    <SectionCard
      label="Library folders"
      description="Where each library is copied from, and where it lands on this machine."
    >
      <div className="hidden grid-cols-[9rem_minmax(0,1fr)_1rem_minmax(0,1fr)] gap-x-4 px-4 pt-2.5 text-[11.5px] text-muted-foreground sm:grid">
        <span />
        <span>On the remote server</span>
        <span />
        <span>On this machine</span>
      </div>
      <SettingList>
        {LIBRARIES.map((library) => (
          <div
            key={library.id}
            className="grid gap-x-4 gap-y-1.5 px-4 py-3 sm:grid-cols-[9rem_minmax(0,1fr)_1rem_minmax(0,1fr)] sm:items-center"
          >
            <div className="flex items-center gap-2.5 text-[13.5px] font-medium text-foreground">
              <ToneIcon icon={library.icon} tone="muted" />
              {library.label}
            </div>
            <EnvValue value={map.get(library.remote)?.value} />
            <IconArrowRight
              className="hidden size-4 text-brand-hover sm:block"
              aria-label="copied to"
            />
            <div className="flex items-center gap-1.5 sm:block">
              <IconArrowDown className="size-3.5 shrink-0 text-brand-hover sm:hidden" aria-hidden />
              <EnvValue value={map.get(library.local)?.value} />
            </div>
          </div>
        ))}
        <SettingRow
          stack
          label="Backups"
          description="Every file a sync replaces or removes is moved here first, so it can be put back."
          icon={<ToneIcon icon={IconArchive} tone="muted" />}
        >
          <EnvValue value={map.get("BACKUP_PATH")?.value} />
        </SettingRow>
      </SettingList>
      <EnvNote />
    </SectionCard>
  );
}

/**
 * The auto-delete rule, read only.
 *
 * The rule has grown past three numbers and is changed in one place, the
 * Backups page, next to the list of what it would remove. This card says what
 * the rule is and leads there, so two screens can never disagree about it.
 */
function AutoDeleteSection() {
  const rule = useRetentionRule();
  const words = rule.data?.in_words ?? [];
  const on = Boolean(rule.data?.enabled);

  return (
    <SectionCard
      label="Auto-delete of old backups"
      description="Oldest backups are deleted first by this rule. Pinned backups and active Undo copies are never deleted."
      actions={
        <Button
          variant="outline"
          size="sm"
          className="h-9 text-[13.5px] max-sm:h-11"
          render={<Link to="/backups" search={{ tab: "storage" }} />}
        >
          Manage on Backups
          <IconArrowRight className="size-4" />
        </Button>
      }
    >
      <div className="space-y-3 px-4 py-3.5">
        {rule.isLoading ? (
          <Skeleton className="h-12 w-full" />
        ) : rule.isError || !rule.data ? (
          <p className="text-[13px] text-muted-foreground">
            {errorText(rule.error, "Could not load the auto-delete rule.")}
          </p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2.5">
              <span
                className={cn(
                  "rounded-full border px-2.5 py-0.5 text-[11.5px] font-bold tracking-wide uppercase",
                  on
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : "border-border bg-muted/40 text-muted-foreground"
                )}
              >
                {on ? "On" : "Off"}
              </span>
              <span className="text-[13.5px] text-foreground-2">
                {on
                  ? rule.data.daily
                    ? "Runs after sync/Explore backups and once every 24 hours."
                    : "Runs only after a sync or Explore backup (daily run is off)."
                  : "Off: backups are kept until deleted manually."}
              </span>
            </div>
            <ul className="space-y-1.5 text-[13.5px]">
              {words.map((line) => (
                <li key={line} className="flex gap-2.5 text-pretty text-foreground/90">
                  <span aria-hidden className="mt-[8px] size-1.5 flex-none rounded-full bg-brand" />
                  <span>{line}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </SectionCard>
  );
}

export function SyncingTab() {
  return (
    <div className="space-y-4">
      <AutoSyncSection />
      <FoldersSection />
      <AutoDeleteSection />
    </div>
  );
}
