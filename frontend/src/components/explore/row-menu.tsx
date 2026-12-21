import { createContext, Fragment, useContext, useId, useMemo, useState } from "react";
import type { IconDots } from "@tabler/icons-react";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu";
import { DropdownMenuItem, DropdownMenuSeparator } from "@/components/ui/dropdown-menu";
import { ScrollArea } from "@/components/ui/scroll-area";

/**
 * The menu of a row in Explore: what a right click opens, and what the ⋯ on a
 * row holds. Both draw the same list, so the two can never disagree.
 *
 * One menu serves a whole view. A row only says what its menu holds at the
 * moment it is right-clicked; the view draws it at the pointer. A long press
 * opens it where the browser reports one as a right click (Android); on other
 * touch screens rows behave as before.
 */

export interface MenuEntry {
  key: string;
  label: string;
  Icon: typeof IconDots;
  onClick: () => void;
  /** Shown, but cannot be chosen now. */
  off?: boolean;
  danger?: boolean;
}

export interface MenuSpec {
  /** A line above the items, for why some of them are off. */
  note?: string;
  /** A line is drawn between groups. Empty groups are left out. */
  groups: MenuEntry[][];
}

const PARTS = {
  dropdown: { Item: DropdownMenuItem, Separator: DropdownMenuSeparator },
  context: { Item: ContextMenuItem, Separator: ContextMenuSeparator },
};

export function MenuItems({ spec, kind }: { spec: MenuSpec; kind: keyof typeof PARTS }) {
  const { Item, Separator } = PARTS[kind];
  const groups = spec.groups.filter((group) => group.length > 0);
  return (
    <>
      {spec.note && (
        <p className="max-w-56 px-1.5 py-1 text-[0.8125rem] leading-snug text-muted-foreground">
          {spec.note}
        </p>
      )}
      {groups.map((group, index) => (
        <Fragment key={group[0].key}>
          {index > 0 && <Separator />}
          {group.map(({ key, label, Icon, onClick, off, danger }) => (
            <Item
              key={key}
              disabled={off}
              variant={danger ? "destructive" : "default"}
              onClick={onClick}
            >
              <Icon />
              {label}
            </Item>
          ))}
        </Fragment>
      ))}
    </>
  );
}

interface Aimed {
  id: string;
  spec: MenuSpec;
}

const MenuContext = createContext<{
  /** The row whose menu is open. */
  openId: string | null;
  aim: (id: string, spec: MenuSpec) => void;
} | null>(null);

/** Wraps a view: every `MenuTarget` inside it opens this one menu. */
export function RowMenus({ children }: { children: React.ReactNode }) {
  const [aimed, setAimed] = useState<Aimed | null>(null);
  const [open, setOpen] = useState(false);
  const value = useMemo(
    () => ({
      openId: open ? (aimed?.id ?? null) : null,
      aim: (id: string, spec: MenuSpec) => setAimed({ id, spec }),
    }),
    [open, aimed]
  );
  return (
    <ContextMenu onOpenChange={setOpen}>
      <MenuContext.Provider value={value}>{children}</MenuContext.Provider>
      <ContextMenuContent className="min-w-44">
        {aimed && <MenuItems spec={aimed.spec} kind="context" />}
      </ContextMenuContent>
    </ContextMenu>
  );
}

/**
 * Something that answers a right click with a menu. `render` is the element it
 * is drawn as; while its menu is open it carries `data-menu-open`.
 *
 * `menu` is read at the right click, so it always describes the row as it is
 * then. Returning nothing passes the click on to whatever this sits inside.
 */
export function MenuTarget({
  menu,
  render,
  children,
}: {
  menu: () => MenuSpec | null;
  render: React.ReactElement<Record<string, unknown>>;
  children?: React.ReactNode;
}) {
  const context = useContext(MenuContext);
  const id = useId();
  if (!context) throw new Error("MenuTarget must be inside RowMenus");
  return (
    <ContextMenuTrigger
      render={render}
      data-menu-open={context.openId === id ? "" : undefined}
      onContextMenu={(event) => {
        const spec = menu();
        if (spec && spec.groups.some((group) => group.length > 0)) context.aim(id, spec);
        else event.preventBaseUIHandler();
      }}
      // Long press is left to the browser, which reports it as a right click
      // where the platform has one. A second timer here is not needed.
      onTouchStart={(event) => event.preventBaseUIHandler()}
    >
      {children}
    </ContextMenuTrigger>
  );
}

/** A scrolling list whose empty space answers a right click too. */
export function MenuScrollArea({
  menu,
  className,
  children,
}: {
  menu?: () => MenuSpec | null;
  className?: string;
  children: React.ReactNode;
}) {
  if (!menu) return <ScrollArea className={className}>{children}</ScrollArea>;
  return (
    <MenuTarget menu={menu} render={<ScrollArea className={className} />}>
      {children}
    </MenuTarget>
  );
}
