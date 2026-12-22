import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const extractor = fileURLToPath(new URL('../sdk_reference.py', import.meta.url));
const root = new URL('../../', import.meta.url);

// Vite tracks the Python sources for both dev reloads and production builds.
export const sdkReference = {
  name: 'mission-control-sdk-reference',
  resolveId(id) {
    if (id === 'virtual:sdk-reference') return '\0' + id;
  },
  load(id) {
    if (id !== '\0virtual:sdk-reference') return;
    this.addWatchFile(extractor);
    const python = process.platform === 'win32' ? 'python' : 'python3';
    const { files, groups } = JSON.parse(execFileSync(python, [extractor], { encoding: 'utf8' }));
    for (const file of files) this.addWatchFile(fileURLToPath(new URL(file, root)));
    return 'export default ' + JSON.stringify(groups);
  },
};
