"use client";

import dynamic from "next/dynamic";
import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";

// Sohbet ağırdır (ses, akış, markdown); yalnız ilk açılışta yüklenir.
const AssistantChat = dynamic(() => import("./AssistantChat"), {
  ssr: false,
  loading: () => <p className="asst-loading" role="status">Asistan yükleniyor…</p>,
});

/** Bu sayfalarda yüzen asistan gösterilmez: /chat zaten asistanın kendisi,
 *  /charts ise sembole özel kendi asistan çekmecesini taşır. */
const HIDDEN_PATHS = ["/chat", "/charts"];

/** Başka bir yerden açmak için: window.dispatchEvent(new Event("open-assistant")). */
export const OPEN_ASSISTANT_EVENT = "open-assistant";

function Sparkle() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3l1.9 4.7L18.6 9.6l-4.7 1.9L12 16.2l-1.9-4.7L5.4 9.6l4.7-1.9L12 3z" />
      <path d="M19 15l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8.8-2z" />
    </svg>
  );
}

/** Tüm sayfalarda sağ altta açılan sohbet asistanı. */
export default function AssistantWidget() {
  const pathname = usePathname() || "";
  const [open, setOpen] = useState(false);
  // İlk açılıştan sonra bağlı kalır: kapatınca sürmekte olan yanıt ve konuşma kaybolmaz.
  const [mounted, setMounted] = useState(false);
  const hidden = HIDDEN_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));

  const openPanel = () => {
    setMounted(true);
    setOpen(true);
  };

  useEffect(() => {
    const onOpen = () => openPanel();
    window.addEventListener(OPEN_ASSISTANT_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_ASSISTANT_EVENT, onOpen);
  }, []);

  // Sayfa değişince paneli kapat (mobilde tam ekran sayfayı örter).
  useEffect(() => {
    setOpen(false);
  }, [pathname]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    const root = document.documentElement;
    root.classList.add("asst-open");
    return () => {
      window.removeEventListener("keydown", onKey);
      root.classList.remove("asst-open");
    };
  }, [open]);

  if (hidden) return null;

  return (
    <>
      {!open && (
        <button type="button" className="asst-fab" onClick={openPanel} aria-label="Asistanı aç" aria-haspopup="dialog">
          <Sparkle />
          <span>Asistan</span>
        </button>
      )}
      {mounted && (
        <div className={`asst-panel${open ? " open" : ""}`} role="dialog" aria-label="Asistan" aria-hidden={!open}>
          <AssistantChat embedded onClose={() => setOpen(false)} />
        </div>
      )}
    </>
  );
}
