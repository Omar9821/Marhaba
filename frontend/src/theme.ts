// Design tokens for this app (light theme). Keys match the "color" block of /app/design_guidelines.json.
import { useMemo } from "react";
import { Appearance, StyleSheet, useColorScheme } from "react-native";

export type ColorScheme = "light" | "dark";

const light = {
  // هوية GLASSTA: أزرق الشعار #1E5D7C وأحمره #EB1B28
  surface: "#ffffff",
  onSurface: "#10202b",
  surfaceSecondary: "#f4f7f9",
  onSurfaceSecondary: "#10202b",
  surfaceTertiary: "#e7eef2",
  onSurfaceTertiary: "#10202b",
  surfaceInverse: "#132b3b",
  onSurfaceInverse: "#ffffff",
  muted: "#617789",

  brand: "#134560",
  onBrand: "#ffffff",
  brandPrimary: "#1e5d7c",
  onBrandPrimary: "#ffffff",
  brandSecondary: "#86adc2",
  onBrandSecondary: "#ffffff",
  brandTertiary: "#e3eef5",
  onBrandTertiary: "#10202b",
  accent: "#eb1b28",
  onAccent: "#ffffff",

  success: "#1e5d7c",
  onSuccess: "#ffffff",
  warning: "#b4421a",
  onWarning: "#ffffff",
  error: "#c8121f",
  onError: "#ffffff",
  info: "#1e5d7c",
  onInfo: "#ffffff",

  border: "#dde5ea",
  borderStrong: "#9db3c1",
  divider: "#e5ecf0",

  successSoft: "#e3eef5",
  warningSoft: "#fbebe4",
  errorSoft: "#fde7e9",
  scrim: "rgba(16,32,43,0.45)",
};

export type ThemeColors = typeof light;

export const defaultScheme = "light" satisfies ColorScheme;

export const themes: { light: ThemeColors; dark?: ThemeColors } = { light };

export function setColorScheme(scheme: ColorScheme | null) {
  Appearance.setColorScheme?.(scheme ?? "unspecified");
}

setColorScheme?.(themes.dark ? null : defaultScheme);

export function useTheme(): { scheme: ColorScheme; colors: ThemeColors } {
  const system = useColorScheme();
  const scheme: ColorScheme = (system === "light" || system === "dark") && themes[system] ? system : defaultScheme;
  return { scheme, colors: themes[scheme] ?? themes.light };
}

export function makeStyles<T extends StyleSheet.NamedStyles<T> | StyleSheet.NamedStyles<any>>(
  factory: (colors: ThemeColors) => T & StyleSheet.NamedStyles<any>,
): () => T {
  return function useStyles(): T {
    const { colors } = useTheme();
    return useMemo(() => StyleSheet.create(factory(colors)), [colors]);
  };
}
