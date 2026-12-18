// Stand-ins for the three next/dist helpers Pascal's NodeIconImage reads (stage D9; see next-image.tsx).
import { createContext } from "react";

export type ImageConfigComplete = { domains: string[]; remotePatterns: unknown[] };
export const imageConfigDefault: ImageConfigComplete = { domains: [], remotePatterns: [] };
export const ImageConfigContext = createContext<ImageConfigComplete>(imageConfigDefault);
/** No remote host is allowed: the console fetches no image from outside. */
export function hasRemoteMatch(): boolean {
  return false;
}
