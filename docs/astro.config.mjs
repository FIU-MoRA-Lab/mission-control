// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

export default defineConfig({
  trailingSlash: 'always',
  integrations: [starlight({
    title: 'Mission Control',
    description: 'Operate boats, write control experiments, and collect sensor readings across your fleet.',
    logo: { src: './src/assets/mark.svg' },
    favicon: '/favicon.svg',
    customCss: ['./src/styles/custom.css'],
    sidebar: [
      { label: 'Overview', slug: '' },
      { label: 'Get started', items: [
        { label: 'Installation', slug: 'start/installation' },
        { label: 'Run the UI', slug: 'start/ui' },
        { label: 'Run code mode', slug: 'start/code-mode' },
      ] },
      { label: 'Control SDK', items: [
        { label: 'Choose a boat SDK', slug: 'sdk/overview' },
        { label: 'Heron & BlueBoat', slug: 'sdk/bluerobotics' },
        { label: 'Surveyor', slug: 'sdk/surveyor' },
      ] },
      { label: 'Fleet & sensors', items: [
        { label: 'Set up a fleet', slug: 'fleet/setup' },
        { label: 'Add readings', slug: 'fleet/readings' },
        { label: 'Add a sensor', slug: 'sensors/producers' },
        { label: 'Display fleet readings', slug: 'sensors/fleet-display' },
      ] },
      { label: 'Reference', items: [
        { label: 'Commands & configuration', slug: 'reference/commands' },
        { label: 'Troubleshooting', slug: 'reference/troubleshooting' },
      ] },
    ],
  })],
});
