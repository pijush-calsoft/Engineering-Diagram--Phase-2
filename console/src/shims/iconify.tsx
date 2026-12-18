// Stand-in for @iconify/react in Pascal Editor's vendored source (stage D9, OD-92; ../pascal/vendor/VENDOR.md).
// Iconify fetches each icon from its online API at run time; the console makes no such call. Icons named from
// the Lucide set are drawn by lucide-react (already in the console); the few from other sets map to the
// nearest Lucide icon; anything else draws as a small neutral dot.
import { icons, type LucideIcon } from "lucide-react";
import type { CSSProperties, SVGProps } from "react";

const NEAREST: Record<string, string> = {
  "ph:mouse-left-click-fill": "mouse-pointer-click",
  "ph:mouse-right-click-fill": "mouse-pointer-2",
  "ph:mouse-scroll-fill": "mouse",
  "ph:arrow-fat-up": "arrow-big-up",
  "qlementine-icons:mouse-middle-button-16": "mouse",
  "mdi:trash-can-outline": "trash-2",
  "mdi:select-drag": "square-dashed-mouse-pointer",
  "mdi:eraser-variant": "eraser",
  "mdi:cancel": "ban",
  "carbon:cut-out": "scissors",
};

const pascalCase = (name: string) => name.replace(/(^|-)([a-z0-9])/g, (_m, _d, c: string) => c.toUpperCase());

export type IconProps = Omit<SVGProps<SVGSVGElement>, "ref"> & {
  icon: string | { body?: string };
  width?: number | string;
  height?: number | string;
  inline?: boolean;
};

export function Icon({ icon, width, height, color, className, style, inline: _inline, ...rest }: IconProps) {
  const name = typeof icon === "string" ? icon : "";
  const lucide = name.startsWith("lucide:") ? name.slice(7) : NEAREST[name];
  const Found = lucide ? (icons as Record<string, LucideIcon>)[pascalCase(lucide)] : undefined;
  const size = Number(width ?? height ?? 16);
  if (Found) return <Found width={width ?? size} height={height ?? size} color={color} className={className} style={style} {...rest} />;
  const dot: CSSProperties = { display: "inline-block", width: size, height: size, ...style };
  return (
    <span className={className} style={dot} aria-hidden="true">
      <svg width={size} height={size} viewBox="0 0 16 16"><circle cx="8" cy="8" r="2.5" fill={color ?? "currentColor"} /></svg>
    </span>
  );
}

export default Icon;
