function clean(dir) {
  return dir.trim();
}

module.exports = { run: (dir) => clean(dir) };
