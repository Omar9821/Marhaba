import { Image } from "expo-image";
import { LinearGradient } from "expo-linear-gradient";
import React from "react";
import { View, ViewStyle } from "react-native";

import { useTheme } from "@/src/theme";

// شعار GLASSTA: الكامل (مع الاسم) والرمز وحده
const LOGO = require("@/assets/images/logo.png");
const MARK = require("@/assets/images/logo-mark.png");
export const LOGO_RATIO = 904 / 696;
export const MARK_RATIO = 737 / 398;

export function Logo({ height = 120, style }: { height?: number; style?: ViewStyle }) {
  return <Image source={LOGO} contentFit="contain" accessibilityLabel="GLASSTA" style={[{ height, width: height * LOGO_RATIO }, style as any]} />;
}

export function LogoMark({ height = 28 }: { height?: number }) {
  return <Image source={MARK} contentFit="contain" accessibilityLabel="GLASSTA" style={{ height, width: height * MARK_RATIO }} />;
}

/** بطاقة بخلفية بتدرّج أزرق الهوية وشريط أحمر سفلي (تُستعمل مكان الصورة القديمة) */
export function BrandCard({ children, testID, style }: { children: React.ReactNode; testID?: string; style?: ViewStyle }) {
  const { colors } = useTheme();
  return (
    <View testID={testID} style={[{ borderRadius: 20, overflow: "hidden", backgroundColor: colors.brand }, style]}>
      <LinearGradient colors={[colors.brand, colors.brandPrimary]} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }} style={{ position: "absolute", top: 0, left: 0, right: 0, bottom: 0 }} />
      <View style={{ position: "absolute", left: -50, top: -70, width: 190, height: 190, borderRadius: 95, backgroundColor: "rgba(255,255,255,0.07)" }} />
      <View style={{ position: "absolute", left: 30, bottom: -60, width: 130, height: 130, borderRadius: 65, backgroundColor: "rgba(235,27,40,0.22)" }} />
      {children}
      <View style={{ height: 4, backgroundColor: colors.accent }} />
    </View>
  );
}
