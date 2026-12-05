# Studio: Fastify API serving the built Vue app. Build context = repository root.
FROM node:22-slim AS build
WORKDIR /app/studio
COPY studio/package.json studio/package-lock.json ./
COPY studio/api/package.json api/
COPY studio/web/package.json web/
RUN npm ci
COPY studio ./
RUN npm run build

FROM node:22-slim
ENV NODE_ENV=production WEB_DIR=/app/web STUDIO_HOST=0.0.0.0 STUDIO_PORT=3000
WORKDIR /app
COPY --from=build /app/studio/package.json /app/studio/package-lock.json ./
COPY --from=build /app/studio/api/package.json api/
COPY --from=build /app/studio/web/package.json web/
RUN npm ci --omit=dev -w api && npm cache clean --force
COPY --from=build /app/studio/api/dist api/dist
COPY --from=build /app/studio/web/dist web
USER node
CMD ["node", "api/dist/server.js"]
