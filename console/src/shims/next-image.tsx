// Stand-in for next/image in Pascal Editor's vendored source (stage D9, OD-92; ../pascal/vendor/VENDOR.md).
// Pascal's editor runs in Next.js; the console is a Vite app. An image the page holds (data:, blob:) is drawn as
// a plain <img>. Pascal's own panel icons and thumbnails (/icons, /items, /material ... in their app's public
// folder) carry no licence (Pascal's ASSETS.md), so they are not shipped: a neutral tile of the same size
// stands in. Remote images (their hosted catalog) are never fetched.
import { type CSSProperties, forwardRef, type ImgHTMLAttributes } from "react";

type StaticImport = { src: string; width?: number; height?: number };

export type ImageProps = Omit<ImgHTMLAttributes<HTMLImageElement>, "src" | "width" | "height" | "loading"> & {
  src: string | StaticImport;
  alt: string;
  width?: number | `${number}`;
  height?: number | `${number}`;
  fill?: boolean;
  priority?: boolean;
  unoptimized?: boolean;
  quality?: number | `${number}`;
  sizes?: string;
  placeholder?: string;
  blurDataURL?: string;
  loader?: unknown;
  loading?: "lazy" | "eager";
  overrideSrc?: string;
  onLoadingComplete?: unknown;
};

const local = (src: string) => src.startsWith("data:") || src.startsWith("blob:");

const Image = forwardRef<HTMLImageElement, ImageProps>(function Image(props, ref) {
  const {
    src, alt, width, height, fill, style, className,
    priority: _p, unoptimized: _u, quality: _q, placeholder: _ph, blurDataURL: _b, loader: _l,
    overrideSrc: _o, onLoadingComplete: _c, sizes: _s, ...rest
  } = props;
  const url = typeof src === "string" ? src : src.src;
  const box: CSSProperties = fill
    ? { position: "absolute", inset: 0, width: "100%", height: "100%", ...style }
    : { width: width === undefined ? undefined : Number(width), height: height === undefined ? undefined : Number(height), ...style };
  if (local(url)) return <img ref={ref} src={url} alt={alt} className={className} style={box} {...rest} />;
  return <span role="img" aria-label={alt} title={alt} className={`pascal-icon-stand-in ${className ?? ""}`} style={{ display: "inline-block", ...box }} />;
});

export default Image;
