import type { AssetInput } from '@pascal-app/core'

/**
 * A catalog tile: the asset plus optional editor placement metadata.
 * `tool` names the placement tool the tile arms (defaults to the generic
 * `'item'` drop tool) — kinds drawn by their own registry tool (e.g. the
 * modular cabinet) point at that tool id instead.
 */
export type CatalogItem = AssetInput & { tool?: string }

// EDP (stage D9, OD-92): Pascal's catalog lists furniture models on their hosted storage, which carry no
// licence (Pascal's ASSETS.md) and are never fetched by the console; the list is empty. See VENDOR.md.
export const CATALOG_ITEMS: CatalogItem[] = []

export function getDefaultCatalogItem(category: string | null | undefined): AssetInput | null {
  if (!category) return null
  return CATALOG_ITEMS.find((item) => item.category === category) ?? null
}
