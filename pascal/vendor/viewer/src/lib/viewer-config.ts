export type ViewerConfig = {
  assetsBaseUrl?: string
  storageUrl?: string
  /** Base URL for interaction and UI sound files, resolved when played or preloaded. */
  sfxBaseUrl?: string
  /** Base URL for the viewer UI's icons (`viewer/ui`), resolved per render. */
  iconsBaseUrl?: string
  decoders?: {
    dracoPath?: string
    basisPath?: string
  }
}

// EDP (OD-91): the platform never loads from Pascal's hosted services; assets resolve on the console's
// own origin (none are shipped: Pascal's bundled assets are not MIT) unless a host configures otherwise.
// Upstream: export const ASSETS_CDN_URL = 'https://editor.pascal.app'
export const ASSETS_CDN_URL = '/pascal-assets'

let config: ViewerConfig = {}

/** Configure the page's viewer runtime before hydrating or loading assets. */
export function configureViewer(options: ViewerConfig): void {
  config = { ...options, decoders: { ...options.decoders } }
}

/** Resolve at use time so browser hosts need neither Next nor a process polyfill. */
export function getViewerConfig() {
  return {
    assetsBaseUrl:
      config.assetsBaseUrl ??
      ((typeof process !== 'undefined' ? process.env.NEXT_PUBLIC_ASSETS_CDN_URL : undefined) ||
        ASSETS_CDN_URL),
    storageUrl:
      config.storageUrl ??
      (typeof process !== 'undefined' ? process.env.NEXT_PUBLIC_SUPABASE_URL : undefined),
    sfxBaseUrl: config.sfxBaseUrl ?? `${ASSETS_CDN_URL}/audios/sfx`,
    iconsBaseUrl: config.iconsBaseUrl ?? `${ASSETS_CDN_URL}/icons`,
    decoders: {
      dracoPath:
        config.decoders?.dracoPath ?? '/pascal-assets/draco/', // EDP (OD-91): no third-party CDN
      basisPath:
        config.decoders?.basisPath ?? '/pascal-assets/basis/', // EDP (OD-91): no third-party CDN
    },
  }
}
