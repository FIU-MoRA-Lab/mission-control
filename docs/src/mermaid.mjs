import mermaid from 'mermaid';

mermaid.initialize({ securityLevel: 'strict', theme: 'neutral' });

// An SVG image isolates Mermaid's CSS and IDs from the page and other diagrams.
export const mermaidDiagrams = {
  name: 'mermaid-diagrams',
  async code(node) {
    if (node.lang !== 'mermaid') return;
    const { svg } = await mermaid.render('diagram', node.value);
    const src = 'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64');
    const alt = node.value.match(/^\s*accTitle:\s*(.+)$/m)?.[1] || 'Mermaid diagram';
    return {
      type: 'paragraph',
      data: { hName: 'figure', hProperties: { className: ['mermaid-diagram'] } },
      children: [{ type: 'image', url: src, alt }],
    };
  },
};
