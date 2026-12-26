import { IconChartBar, IconChevronRight } from "@tabler/icons-react";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
import { EYEBROW } from "@/components/backups/pop-class";
import { formatBytes } from "@/lib/explore-format";
import { cn } from "@/lib/utils";
import {
  LIBRARY_LABELS,
  REASON_LABELS,
  type BackupLibrary,
  type StorageBreakdown,
} from "@/lib/backup-types";

/**
 * Where the space in Backups goes — four clean sub-cards sharing one total.
 */

const KIND_LABELS: Record<string, string> = {
  slot: "Video versions",
  extras: "Artwork and info files",
  unsorted: "Unidentified files",
};

const KIND_HINTS: Record<string, string> = {
  slot: "Old versions of episodes and movies.",
  extras: "Posters, subtitles and info files replaced with their video.",
  unsorted: "Files in Backups that no title could be matched to.",
};

function libraryLabel(library: string | null): string {
  if (!library || library === "none") return "No library";
  return LIBRARY_LABELS[library as BackupLibrary] ?? library;
}

export function StorageBreakdownCard({
  breakdown,
  reasons,
  total,
  onPickTitle,
}: {
  breakdown: StorageBreakdown | undefined;
  reasons?: Record<string, string>;
  total: number;
  onPickTitle?: (library: BackupLibrary, title: string) => void;
}) {
  const empty = !breakdown || (!breakdown.by_library.length && !breakdown.by_kind.length);
  const reasonText = (reason: string) =>
    reasons?.[reason] ??
    REASON_LABELS[reason] ??
    (reason === "unknown" ? "Reason not recorded" : reason);

  return (
    <SectionCard
      label="Where the space goes"
      description={`Backups holds ${formatBytes(total)} in all. Each bar is a share of that total.`}
    >
      {empty ? (
        <SectionEmpty
          icon={IconChartBar}
          title="Nothing is kept yet"
          hint="Once a sync replaces a file, the old one is counted here."
        />
      ) : (
        <div className="grid gap-4 p-4 lg:grid-cols-2">
          <Group title="By library">
            {breakdown.by_library.map((row) => (
              <Bar
                key={row.library}
                label={libraryLabel(row.library)}
                note={`${row.versions} version${row.versions === 1 ? "" : "s"} · ${row.titles} title${row.titles === 1 ? "" : "s"}`}
                size={row.size}
                total={total}
              />
            ))}
          </Group>

          <Group title="By why it was kept">
            {breakdown.by_reason.map((row) => (
              <Bar
                key={row.reason}
                label={reasonText(row.reason)}
                note={`${row.versions} version${row.versions === 1 ? "" : "s"}`}
                size={row.size}
                total={total}
              />
            ))}
          </Group>

          <Group title="By what it is">
            {breakdown.by_kind.map((row) => (
              <Bar
                key={row.kind}
                label={KIND_LABELS[row.kind] ?? row.kind}
                note={[
                  `${row.versions} version${row.versions === 1 ? "" : "s"}`,
                  row.pinned ? `${row.pinned} pinned` : null,
                  KIND_HINTS[row.kind] ?? null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
                size={row.size}
                total={total}
                tone={row.kind === "unsorted" ? "warn" : "brand"}
              />
            ))}
          </Group>

          <Group title="Largest titles">
            {breakdown.largest_titles.length === 0 && (
              <p className="text-[13.5px] text-foreground-2">No title has a version yet.</p>
            )}
            {breakdown.largest_titles.map((row) => {
              const library = row.library as BackupLibrary | null;
              const pick =
                onPickTitle && library && library in LIBRARY_LABELS
                  ? () => onPickTitle(library, row.title)
                  : undefined;
              return (
                <Bar
                  key={`${row.library}/${row.title}`}
                  label={row.title}
                  note={`${libraryLabel(row.library)} · ${row.versions} version${row.versions === 1 ? "" : "s"}`}
                  size={row.size}
                  total={total}
                  onClick={pick}
                />
              );
            })}
          </Group>
        </div>
      )}
    </SectionCard>
  );
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="min-w-0 space-y-3 rounded-xl border border-border/80 bg-well/40 p-4">
      <h3 className={EYEBROW}>{title}</h3>
      <div className="space-y-3.5">{children}</div>
    </section>
  );
}

function Bar({
  label,
  note,
  size,
  total,
  tone = "brand",
  onClick,
}: {
  label: string;
  note: string;
  size: number;
  total: number;
  tone?: "brand" | "warn";
  onClick?: () => void;
}) {
  const share = total > 0 ? Math.min(100, (size / total) * 100) : 0;
  const body = (
    <>
      <div className="flex items-baseline gap-2">
        <span className="min-w-0 flex-1 text-[14px] font-semibold break-words text-foreground">
          {label}
        </span>
        <span className="flex-none font-mono text-[13px] font-medium text-foreground tabular-nums">
          {formatBytes(size)}
        </span>
        <span className="w-10 flex-none text-right font-mono text-[12.5px] text-foreground-2 tabular-nums">
          {share >= 1 || share === 0 ? `${Math.round(share)}%` : "<1%"}
        </span>
        {onClick && (
          <IconChevronRight className="size-4 flex-none self-center text-muted-foreground" />
        )}
      </div>
      <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-white/8">
        <div
          className={cn(
            "h-full rounded-full",
            tone === "warn" ? "bg-amber-400" : "bg-brand-gradient-x"
          )}
          style={{ width: `${size > 0 ? Math.max(share, 1.5) : 0}%` }}
        />
      </div>
      <div className="mt-1 text-[13px] text-pretty text-foreground-2">{note}</div>
    </>
  );
  if (!onClick) return <div>{body}</div>;
  return (
    <button
      type="button"
      onClick={onClick}
      className="-mx-2 block w-[calc(100%+1rem)] rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-elevated/70 focus-visible:bg-elevated/70 focus-visible:outline-none"
    >
      {body}
    </button>
  );
}
