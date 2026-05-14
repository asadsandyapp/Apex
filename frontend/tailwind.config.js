/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx,ts,tsx}'],
  theme: {
    extend: {
      colors: {
        bg:   '#020408',
        bg1:  '#060d14',
        bg2:  '#0a1520',
        bg3:  '#0f1e2e',
        line: '#1a2d42',
        line2:'#243a52',
        cyan: '#00d4ff',
        cyan2:'#0090cc',
        green:'#00e676',
        green2:'#00a152',
        red:  '#ff1744',
        red2: '#b71c1c',
        gold: '#ffc400',
        // Primary / secondary / muted — tuned for ~WCAG-friendly contrast on bg #020408
        text: '#e8eef5',
        text2:'#b4c9d9',
        text3:'#8aa8bd',
      },
      fontFamily: {
        mono:    ['"IBM Plex Mono"', 'monospace'],
        display: ['"Bebas Neue"', 'sans-serif'],
        body:    ['"DM Sans"', 'sans-serif'],
      },
      boxShadow: {
        glow: '0 0 0 1px rgba(0,212,255,.25), 0 8px 30px -10px rgba(0,212,255,.25)',
      },
    },
  },
  plugins: [],
};
