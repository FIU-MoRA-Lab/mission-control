// @ts-check
import { defineConfig } from 'astro/config';
import { satteri } from '@astrojs/markdown-satteri';
import { mermaidDiagrams } from './src/mermaid.mjs';
import { sdkReference } from './src/sdk-reference.mjs';
import starlight from '@astrojs/starlight';

export default defineConfig({
  site: process.env.PAGES_SITE,
  base: process.env.PAGES_BASE || '/',
  vite: { plugins: [sdkReference] },
  markdown: { processor: satteri({ mdastPlugins: [mermaidDiagrams] }) },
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
      { label: 'Connections', items: [
        { label: 'Choose your connection', slug: 'start/transports' },
        { label: 'Direct', slug: 'start/direct' },
        { label: 'ROS', slug: 'start/ros' },
        { label: 'ROS recording and sharing', slug: 'start/recording' },
      ] },
      { label: 'Boats', items: [
        { label: 'Blue Robotics · Heron & BlueBoat', slug: 'boats/bluerobotics' },
        { label: 'SeaRobotics · Surveyor', slug: 'boats/surveyor' },
      ] },
      { label: 'Control SDK', items: [
        { label: 'Read GPS and record', slug: 'sdk/overview' },
        { label: 'Control and motion', slug: 'sdk/motion' },
        { label: 'Waypoints', slug: 'sdk/routes' },
      ] },
      { label: 'Controller extensions', items: [
        { label: 'Heron & BlueBoat tools', slug: 'sdk/bluerobotics' },
        { label: 'Surveyor tools', slug: 'sdk/surveyor' },
        { label: 'Controller APIs', slug: 'reference/controllers' },
      ] },
      { label: 'Fleet & sensors', items: [
        { label: 'Set up a fleet', slug: 'fleet/setup' },
        { label: 'Add readings', slug: 'fleet/readings' },
        { label: 'Add a sensor', slug: 'sensors/producers' },
        { label: 'Display fleet readings', slug: 'sensors/fleet-display' },
      ] },
      { label: 'Reference', items: [
        { label: 'Python SDK API', slug: 'reference/sdk' },
        { label: 'Commands & configuration', slug: 'reference/commands' },
        { label: 'Troubleshooting', slug: 'reference/troubleshooting' },
      ] },
    ],
  })],
});
