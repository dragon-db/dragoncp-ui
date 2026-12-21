import { IconChevronRight } from "@tabler/icons-react";

export function Facts({ items }: { items: Array<[string, string, string?]> }) {
  return (
    <dl className="ex-facts">
      {items.map(([key, value, sub]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>
            {value}
            {sub && <span> {sub}</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export interface ActionProps {
  Icon: typeof IconChevronRight;
  title: string;
  detail: string;
  onClick: () => void;
  primary?: boolean;
  danger?: boolean;
  /** Show why an action is unavailable in place of its description. */
  off?: string;
}

export function Action({ Icon, title, detail, onClick, primary, danger, off }: ActionProps) {
  return (
    <button
      type="button"
      className="ex-action"
      data-tone={off ? undefined : primary ? "primary" : danger ? "danger" : undefined}
      disabled={Boolean(off)}
      onClick={onClick}
    >
      <Icon aria-hidden />
      <span>
        <strong className="font-medium">{title}</strong>
        {(off || detail) && <span>{off || detail}</span>}
      </span>
      {!off && <IconChevronRight aria-hidden />}
    </button>
  );
}
