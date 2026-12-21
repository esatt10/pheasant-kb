export function createStore(area) {
  return {
    async read(key, fallback) {
      const found = await area.get([key]);
      return found[key] === undefined ? fallback : found[key];
    },
    async write(key, value) {
      await area.set({ [key]: value });
    },
  };
}
