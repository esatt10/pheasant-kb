FROM node:22-alpine
WORKDIR /worker
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts
COPY server.cjs calculate.cjs ./
USER node
ENTRYPOINT ["node", "/worker/server.cjs"]
