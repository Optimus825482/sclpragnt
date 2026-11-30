# 2026-10-15 (denetim düzeltmesi, §5 P2): node:20 → node:22-alpine. Node 20
# Nisan 2026'da EOL; iki Node imajı (frontend,
# whatsapp-bridge) artık aynı tabanda. sha256 digest sabitlemesi ağ erişimi
# olmadan yapılamadı — tag sabitleme ile yetinildi.
FROM node:22-alpine AS deps
WORKDIR /app
COPY package*.json ./
RUN npm ci

FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
ARG NEXT_PUBLIC_VAPID_PUBLIC_KEY=""
ENV NEXT_PUBLIC_API_URL=
ENV NEXT_PUBLIC_WS_URL=
ENV NEXT_PUBLIC_VAPID_PUBLIC_KEY=${NEXT_PUBLIC_VAPID_PUBLIC_KEY}
# 2026-11-30 (deploy düzeltmesi): `npm run build` içindeki "Running TypeScript"
# adımı konteynerde OOM ile düştü — log: "FATAL ERROR: Ineffective mark-compacts
# near heap limit", heap ~390 MB. React 19 + Astryx tipleri tip kontrolünü
# ağırlaştırdı; Alpine imajında varsayılan old-space bu iş için yetersiz.
# Açık heap sınırı verilir (host 8 GB, build aşaması; runtime imajını etkilemez).
# Coolify `NODE_OPTIONS` build-arg'ı gönderirse o korunur, yoksa 4096 kullanılır.
ARG NODE_OPTIONS
RUN NODE_OPTIONS="${NODE_OPTIONS} --max-old-space-size=4096" npm run build

FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production PORT=3004
# Next.js yalnızca $HOSTNAME değerine bağlanıyor; varsayılanda container
# hostname'i kullanıyor → 127.0.0.1/localhost'ta dinlemiyor → healthcheck
# "Connection refused" ile unhealthy düşüyor (gateway timeout + route düşmesi).
# 0.0.0.0 ile tüm arayüzlere (localhost dahil) bağlanır.
ENV HOSTNAME=0.0.0.0
COPY --from=build /app/public ./public
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
# 2026-10-07 (P1-11 #4): Next.js runner root çalışıyordu. Next standalone
# sunucusu build çıktısını yalnızca OKUR (runtime'da diske yazmaz), bu yüzden
# dosyaları node kullanıcısına devretmek gerekmez; imaja GÖMÜLÜ `node`
# kullanıcısı (uid 1000, Alpine'da hazır gelir) yeterli ve en az ayrıcalıklıdır.
# `chown` yalnızca COPY ile oluşan sahipliği netleştirmek için değil,
# gelecekte bir runtime yazımı eklenirse fail-closed olmasın diye de var.
RUN chown -R node:node /app
USER node
EXPOSE 3004
CMD ["node", "server.js"]
