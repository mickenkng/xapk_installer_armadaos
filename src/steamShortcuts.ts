import type { LaunchSpec } from "./types";

export async function addToSteam(launch: LaunchSpec, existingAppId?: number | null): Promise<number> {
  const client = window.SteamClient?.Apps;
  if (!client?.AddShortcut) {
    throw new Error("Steam shortcut API is unavailable");
  }
  const appid =
    existingAppId && existingAppId > 0
      ? existingAppId
      : Number(
          await client.AddShortcut(
            launch.name,
            launch.exe,
            launch.startDir,
            launch.launchOptions || ""
          )
        );
  if (!appid) {
    throw new Error("Failed to create Steam shortcut");
  }
  try {
    client.SetShortcutName?.(appid, launch.name);
  } catch {
    // Best-effort rename
  }
  if (typeof launch.launchOptions === "string") {
    try {
      if (client.SetShortcutLaunchOptions) {
        client.SetShortcutLaunchOptions(appid, launch.launchOptions);
      } else if (client.SetAppLaunchOptions) {
        await client.SetAppLaunchOptions(appid, launch.launchOptions);
      }
    } catch {
      try {
        await client.SetAppLaunchOptions?.(appid, launch.launchOptions);
      } catch {
        // Best-effort launch options
      }
    }
  }
  if (launch.compatTool) {
    if (!client.SpecifyCompatTool) {
      throw new Error("Steam compatibility tool API is unavailable");
    }
    await client.SpecifyCompatTool(appid, launch.compatTool);
  }
  return appid;
}

export function removeFromSteam(appid: number): void {
  const client = window.SteamClient?.Apps;
  if (client?.RemoveShortcut && appid > 0) {
    client.RemoveShortcut(appid);
  }
}

export function shortcutGameId(appid: number): string {
  return ((BigInt(appid >>> 0) << 32n) | 0x02000000n).toString();
}

export function launchShortcut(appid: number): void {
  const gameid = shortcutGameId(appid);
  const apps = window.SteamClient?.Apps;
  if (apps?.RunGame) {
    apps.RunGame(gameid, "", -1, 100);
    return;
  }
  const url = window.SteamClient?.URL;
  if (url?.ExecuteSteamURL) {
    url.ExecuteSteamURL(`steam://rungameid/${gameid}`);
    return;
  }
  throw new Error("Steam launch API is unavailable");
}
