"use client";
import { usePathname } from "next/navigation";

const labels: Record<string, string> = {
  "/": "Canlı Terminal",
  "/portfolio": "Sanal Portföy",
  "/monitoring": "Radar & Hız Avcısı",
  "/futures-ignition": "Vadeli Ateşleme Radarı",
  "/monitor": "Monitor",
  "/charts": "Grafik",
  "/technical-charts": "Teknik Grafik (4'lü Ekran)",
  "/binance-tr": "Binance TR Canlı İşlem",
  "/reports": "Raporlar",
  "/settings": "Ayarlar",
  "/admin": "Yönetim Merkezi",
  "/profile": "Kullanıcı Profili",
  "/database": "Veritabanı",
  "/audit-logs": "Olay Kayıtları",
  "/macd-monitor": "MACD Monitör",
  "/users": "Kullanıcı Yönetimi",
  "/chat": "Chat Merkezi",
  "/symbol-analysis": "Sembol Analizi",
  "/system-health": "Sistem Sağlığı",
};

export default function TopBar() {
  const pathname = usePathname();
  const currentTitle =
    labels[pathname] ||
    Object.entries(labels).find(([path]) => path !== "/" && pathname.startsWith(path))?.[1] ||
    "Scalper Agent";

  return (
    <div className="topbar">
      <div>
        <p className="topbar-kicker">SCALPERAGENT · PAPER TRADING</p>
        <p className="topbar-title">{currentTitle}</p>
      </div>
      <div className="topbar-status">
        <span className="status-dot" aria-hidden="true" /> CANLI PUBLIC DATA
      </div>
    </div>
  );
}
