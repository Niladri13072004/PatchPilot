FROM node:24-bookworm-slim AS build
WORKDIR /studio
COPY package.json package-lock.json ./
RUN npm ci
ENV NEXT_TELEMETRY_DISABLED=1
COPY app ./app
COPY next.config.mjs tsconfig.json ./
RUN npm run build
EXPOSE 3000
CMD ["npm", "run", "start"]
