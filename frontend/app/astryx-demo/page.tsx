"use client";

// 2026-11-30: Astryx prototipi — "Sistem Sağlığı" ekranı.
// Panelin geri kalanına DOKUNMAZ: global CSS (reset + astryx) yalnız bu rotada
// yüklenir. Astryx konvansiyonları:
//   - layout dışarıdan içeriye (Layout → Section → Grid/Table)
//   - yoğun veri = Table satırları; KPI kutuları = Card (ayrık widget)
//   - Badge yalnız durum/sayaç, metin `label` prop'unda
//   - ham hex/px yok; ölçüler prop ölçeğinden (padding={4}, gap={3} …)
import "@astryxdesign/core/reset.css";
import "@astryxdesign/core/astryx.css";
// Rota-scoped CSS köprüsü: Tailwind preflight Astryx katmanlarını eziyor (dosya
// başındaki açıklamaya bakın). Yalnız bu rotada yüklenir.
import "./astryx-shim.css";

import { useCallback, useEffect, useState } from "react";

import { Theme } from "@astryxdesign/core/theme";
import { Layout } from "@astryxdesign/core/Layout";
import { Section } from "@astryxdesign/core/Section";
import { Grid } from "@astryxdesign/core/Grid";
import { Stack } from "@astryxdesign/core/Stack";
import { Card } from "@astryxdesign/core/Card";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Table } from "@astryxdesign/core/Table";

import { API_BASE, apiRequest } from "../lib/api";
import { defaultThemeSlug, themes } from "../../astryx-themes";

type Status = "ok" | "warning" | "error" | "info";

type HealthRow = {
  id: string;
  kalem: string;
  deger: string;
  durum: Status;
};

type DonguRow = { id: string; dongu: string; tur: number; durum: Status };

const STATUS_BADGE: Record<Status, { label: string; variant: "success" | "warning" | "error" | "info" }> = {
  ok: { label: "Sağlıklı", variant: "success" },
  warning: { label: "Dikkat", variant: "warning" },
  error: { label: "Sorun", variant: "error" },
  info: { label: "Bilgi", variant: "info" },
};

export default function AstryxDemoPage() {
  const [health, setHealth] = useState<Record<string, unknown> | null>(null);
  const [hata, setHata] = useState("");
  const [yukleniyor, setYukleniyor] = useState(true);
  const [donguTikleri, setDonguTikleri] = useState<Record<string, number>>({});

  const yukle = useCallback(async () => {
    setYukleniyor(true);
    setHata("");
    try {
      const yanit = await apiRequest(`${API_BASE}/api/system/health`, { cache: "no-store" });
      if (!yanit.ok) throw new Error(`Sağlık ucu ${yanit.status} döndü`);
      setHealth(await yanit.json());
    } catch (exc) {
      setHealth(null);
      setHata(exc instanceof Error ? exc.message : "Sağlık verisi alınamadı");
    } finally {
      setYukleniyor(false);
    }
    // Döngü tur sayaçları: /metrics metin çıktısından (token yoksa sessizce boş).
    try {
      const m = await apiRequest(`${API_BASE}/metrics`, { cache: "no-store" });
      if (!m.ok) return;
      const metin = await m.text();
      const sayaclar: Record<string, number> = {};
      for (const satir of metin.split("\n")) {
        const eslesme = /^scalper_loop_ticks_total\{loop="([^"]+)"\}\s+([\d.]+)/.exec(satir);
        if (eslesme) sayaclar[eslesme[1]] = Number(eslesme[2]);
      }
      setDonguTikleri(sayaclar);
    } catch {
      /* metrik yoksa tablo boş kalır; ekranı düşürmez */
    }
  }, []);

  useEffect(() => {
    void yukle();
  }, [yukle]);

  const market = (health?.market ?? {}) as Record<string, number | string | null>;
  const db = (health?.database ?? {}) as Record<string, string | boolean>;
  const portfoy = (health?.portfolio ?? {}) as Record<string, number | null>;
  const llm = (health?.llm ?? {}) as Record<string, boolean | string | null>;
  const safety = (health?.safety ?? {}) as Record<string, boolean>;

  const saglikRows: HealthRow[] = health
    ? [
        {
          id: "akış",
          kalem: "Piyasa akışı (WS)",
          deger: `${market.symbols ?? 0} sembol · ${market.tickers ?? 0} ticker · taze ${market.fresh_symbols ?? 0}`,
          durum: market.ws_error ? "error" : Number(market.fresh_symbols ?? 0) > 0 ? "ok" : "warning",
        },
        {
          id: "rest",
          kalem: "REST yedeği",
          deger: market.rest_error ? String(market.rest_error) : "hata yok",
          durum: market.rest_error ? "warning" : "ok",
        },
        {
          id: "db",
          kalem: "PostgreSQL",
          deger: `${db.status ?? "—"}${db.vector_extension ? " · pgvector" : ""}`,
          durum: String(db.status ?? "").includes("healthy") ? "ok" : "error",
        },
        {
          id: "llm",
          kalem: "LLM yapılandırması",
          deger: llm.configured ? (llm.active ? "aktif" : "yapılandırıldı, pasif") : "yapılandırılmamış",
          durum: llm.error ? "error" : llm.configured ? "ok" : "warning",
        },
        {
          id: "guvenlik",
          kalem: "Güvenlik",
          deger: safety.paper_only ? "paper-only · gerçek satış kapalı" : "GERÇEK SATIŞ AÇIK",
          durum: safety.paper_only ? "ok" : "error",
        },
      ]
    : [];

  const donguRows: DonguRow[] = Object.entries(donguTikleri)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 8)
    .map(([ad, tur]) => ({ id: ad, dongu: ad, tur, durum: tur > 0 ? "ok" : "warning" }));

  const kolonlar = [
    { key: "kalem", header: "Kalem" },
    { key: "deger", header: "Değer" },
    {
      key: "durum",
      header: "Durum",
      renderCell: (row: HealthRow) => (
        <Badge variant={STATUS_BADGE[row.durum].variant} label={STATUS_BADGE[row.durum].label} />
      ),
    },
  ];

  const donguKolonlari = [
    { key: "dongu", header: "Döngü" },
    { key: "tur", header: "Tur", align: "end" as const },
    {
      key: "durum",
      header: "Durum",
      renderCell: (row: DonguRow) => (
        <Badge variant={STATUS_BADGE[row.durum].variant} label={row.durum === "ok" ? "Tur atıyor" : "Bekliyor"} />
      ),
    },
  ];

  const durum: Status = !health ? "error" : String(health.status) === "ok" ? "ok" : "warning";

  return (
    <Theme theme={themes[defaultThemeSlug]}>
      <Layout
        height="auto"
        contentWidth={960}
        content={
          <Section padding={4} dividers={["bottom"]}>
            <Section padding={2}>
              <Heading level={1}>Sistem sağlığı — Astryx prototipi</Heading>
              <Text as="p" type="supporting">
                Canlı veri: <Text as="span" type="code">{`${API_BASE}/api/system/health`}</Text> ve{" "}
                <Text as="span" type="code">/metrics</Text>. Bu sayfa panelin görünümünü değiştirmez.
              </Text>
            </Section>

            <Grid columns={{ minWidth: 200, max: 4 }} gap={3}>
              <Card padding={4}>
                <Text type="supporting">Genel durum</Text>
                <Heading level={3}>
                  {yukleniyor ? "Yükleniyor…" : hata ? "Bağlantı yok" : String(health?.status ?? "—")}
                </Heading>
                <Badge variant={STATUS_BADGE[durum].variant} label={STATUS_BADGE[durum].label} />
              </Card>
              <Card padding={4}>
                <Text type="supporting">Taze sembol</Text>
                <Heading level={3}>{`${market.fresh_symbols ?? 0} / ${market.symbols ?? 0}`}</Heading>
                <Text type="supporting">{`WS nesli ${market.ws_generation ?? 0}`}</Text>
              </Card>
              <Card padding={4}>
                <Text type="supporting">Açık paper pozisyon</Text>
                <Heading level={3}>{String(portfoy.open_positions ?? 0)}</Heading>
                <Text type="supporting">{`limit ${portfoy.max_open_positions ?? "—"}`}</Text>
              </Card>
              <Card padding={4}>
                <Text type="supporting">Tur atan döngü</Text>
                <Heading level={3}>{String(Object.keys(donguTikleri).length)}</Heading>
                <Text type="supporting">/metrics sayacından</Text>
              </Card>
            </Grid>

            <Section padding={4}>
              <Heading level={2}>Servisler</Heading>
              {hata ? (
                <Text as="p" type="supporting" color="secondary">{hata}</Text>
              ) : (
                <Table data={saglikRows} columns={kolonlar} idKey="id" density="compact" hasHover />
              )}
            </Section>

            <Section padding={4} dividers={["top"]}>
              <Heading level={2}>Döngü turları</Heading>
              <Text as="p" type="supporting">
                Prometheus sayacından okunur; sıfır tur = ilk turu bekliyor.
              </Text>
              {donguRows.length === 0 ? (
                <Text as="p" type="supporting" color="secondary">
                  Metrik okunamadı (uzak scrape için token gerekir).
                </Text>
              ) : (
                <Table data={donguRows} columns={donguKolonlari} idKey="id" density="compact" hasHover />
              )}
            </Section>

            <Section padding={8} dividers={["top"]}>
              <Stack direction="horizontal" gap={2}>
                <Button
                  label={yukleniyor ? "Yenileniyor…" : "Yenile"}
                  variant="primary"
                  onClick={() => void yukle()}
                  isDisabled={yukleniyor}
                />
                <Button label="Panoya dön" variant="ghost" onClick={() => window.history.back()} />
              </Stack>
            </Section>
          </Section>
        }
      />
    </Theme>
  );
}
