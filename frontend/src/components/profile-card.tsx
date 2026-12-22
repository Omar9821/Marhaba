import { useState } from "react";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { Btn, Card, Field, S, T, useToast } from "@/src/ui";

/** تعديل الموظف/المراقب لاسمه وبريد (اسم) دخوله وكلمة مروره. تغيير البريد أو كلمة المرور يطلب كلمة المرور الحالية. */
export function ProfileCard() {
  const { user, refreshUser } = useAuth();
  const toast = useToast();
  const [name, setName] = useState(user?.name ?? "");
  const [email, setEmail] = useState(user?.email ?? "");
  const [cur, setCur] = useState("");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [busy, setBusy] = useState(false);

  const needCurrent = email.trim().toLowerCase() !== (user?.email ?? "") || !!pw;
  const save = async () => {
    if (pw && pw !== pw2) return toast("تأكيد كلمة المرور غير مطابق");
    const body: Record<string, string> = {};
    if (name.trim() !== (user?.name ?? "")) body.name = name.trim();
    if (email.trim().toLowerCase() !== (user?.email ?? "")) body.email = email.trim();
    if (pw) body.new_password = pw;
    if (needCurrent) body.current_password = cur;
    if (!Object.keys(body).filter((k) => k !== "current_password").length) return toast("لا يوجد تغيير");
    setBusy(true);
    try {
      await api.put("/me/profile", body);
      await refreshUser();
      setCur(""); setPw(""); setPw2("");
      toast("تم حفظ التعديلات");
    } catch (e: any) {
      toast(e?.message || "تعذّر الحفظ");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card style={{ gap: S.md }} testID="profile-card">
      <T variant="h3">بيانات الدخول</T>
      <Field testID="profile-name-input" label="الاسم" value={name} onChangeText={setName} />
      <Field testID="profile-email-input" label="البريد الإلكتروني / اسم الدخول" value={email} onChangeText={setEmail} autoCapitalize="none" keyboardType="email-address" />
      <Field testID="profile-new-password-input" label="كلمة مرور جديدة (اتركها فارغة إن لم ترد تغييرها)" value={pw} onChangeText={setPw} secureTextEntry placeholder="6 أحرف على الأقل" />
      {pw ? <Field testID="profile-confirm-password-input" label="تأكيد كلمة المرور الجديدة" value={pw2} onChangeText={setPw2} secureTextEntry /> : null}
      {needCurrent ? <Field testID="profile-current-password-input" label="كلمة المرور الحالية (مطلوبة لتغيير البريد أو كلمة المرور)" value={cur} onChangeText={setCur} secureTextEntry /> : null}
      <Btn testID="profile-save-button" title="حفظ التعديلات" onPress={save} loading={busy} />
    </Card>
  );
}
