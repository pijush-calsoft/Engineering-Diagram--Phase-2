// Pascal Editor's packages are built from their vendored source (../pascal/vendor, stage D8, OD-91), which is
// type-checked by its own configuration, not the console's: the console types only what it calls.
declare module "@pascal-app/core" {
  export type PascalSceneNodes = Record<string, { id: string; type: string; parentId: string | null }>;
  export function loadPlugin(plugin: { id: string; apiVersion: number; nodes: unknown[] }): Promise<void>;
  export const useScene: {
    getState(): {
      nodes: PascalSceneNodes;
      rootNodeIds: string[];
      setScene(nodes: PascalSceneNodes, rootNodeIds: string[]): void;
      clearScene(): void;
      setReadOnly?(readOnly: boolean): void;
    };
  };
}
declare module "@pascal-app/viewer" {
  import type { ComponentType, ReactNode } from "react";
  export const Viewer: ComponentType<{
    children?: ReactNode;
    perf?: boolean;
    daylight?: boolean;
    defaultRender?: { textures?: boolean; shading?: string };
  }>;
  export const useViewer: {
    getState(): {
      setLevelMode(mode: "stacked" | "exploded" | "solo" | "manual"): void;
      setWallMode(mode: "up" | "cutaway" | "down" | "translucent"): void;
    };
  };
  export function configureViewer(options: { assetsBaseUrl?: string; sfxBaseUrl?: string; iconsBaseUrl?: string }): void;
}
declare module "@pascal-app/nodes" {
  export const builtinPlugin: { id: string; apiVersion: number; nodes: unknown[] };
}
// Stage D9 (OD-92): Pascal's editor, as the console mounts it.
declare module "@pascal-app/editor" {
  import type { ComponentType, ReactNode } from "react";
  type SceneGraph = { nodes: Record<string, unknown>; rootNodeIds: string[] };
  export type EditorProps = {
    layoutVersion?: "v1" | "v2";
    projectId?: string | null;
    projectName?: string | null;
    onLoad?: () => Promise<SceneGraph | string | null>;
    onSave?: (scene: SceneGraph, options?: { keepalive?: boolean }) => Promise<void>;
    onDirty?: () => void;
    navbarSlot?: ReactNode;
    viewerToolbarRight?: ReactNode;
    disablePostFx?: boolean;
    guardAgainstSceneWipe?: boolean;
  };
  export const Editor: ComponentType<EditorProps>;
}
