FROM node:22-alpine
WORKDIR /worker
COPY server.cjs calculate.cjs ./
USER node
ENTRYPOINT ["node", "/worker/server.cjs"]
