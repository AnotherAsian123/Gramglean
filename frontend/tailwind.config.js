/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        // Theme palette: values live in src/index.css (dark + light).
        carbon: {
          DEFAULT: "rgb(var(--carbon-default) / <alpha-value>)",
          500: "rgb(var(--carbon-500) / <alpha-value>)",
          600: "rgb(var(--carbon-600) / <alpha-value>)",
          700: "rgb(var(--carbon-700) / <alpha-value>)",
          800: "rgb(var(--carbon-800) / <alpha-value>)",
          900: "rgb(var(--carbon-900) / <alpha-value>)",
          950: "rgb(var(--carbon-950) / <alpha-value>)",
        },
        mahogany: {
          DEFAULT: "rgb(var(--mahogany-default) / <alpha-value>)",
          300: "rgb(var(--mahogany-300) / <alpha-value>)",
          400: "rgb(var(--mahogany-400) / <alpha-value>)",
          500: "rgb(var(--mahogany-500) / <alpha-value>)",
          600: "rgb(var(--mahogany-600) / <alpha-value>)",
          700: "rgb(var(--mahogany-700) / <alpha-value>)",
          800: "rgb(var(--mahogany-800) / <alpha-value>)",
          900: "rgb(var(--mahogany-900) / <alpha-value>)",
        },
        mauve: {
          DEFAULT: "rgb(var(--mauve-default) / <alpha-value>)",
          300: "rgb(var(--mauve-300) / <alpha-value>)",
          400: "rgb(var(--mauve-400) / <alpha-value>)",
          500: "rgb(var(--mauve-500) / <alpha-value>)",
          600: "rgb(var(--mauve-600) / <alpha-value>)",
          700: "rgb(var(--mauve-700) / <alpha-value>)",
          800: "rgb(var(--mauve-800) / <alpha-value>)",
          900: "rgb(var(--mauve-900) / <alpha-value>)",
        },
        thistle: {
          DEFAULT: "rgb(var(--thistle-default) / <alpha-value>)",
          100: "rgb(var(--thistle-100) / <alpha-value>)",
          200: "rgb(var(--thistle-200) / <alpha-value>)",
          300: "rgb(var(--thistle-300) / <alpha-value>)",
          400: "rgb(var(--thistle-400) / <alpha-value>)",
          500: "rgb(var(--thistle-500) / <alpha-value>)",
          600: "rgb(var(--thistle-600) / <alpha-value>)",
          700: "rgb(var(--thistle-700) / <alpha-value>)",
        },
        rose: {
          DEFAULT: "rgb(var(--rose-default) / <alpha-value>)",
          200: "rgb(var(--rose-200) / <alpha-value>)",
          300: "rgb(var(--rose-300) / <alpha-value>)",
          400: "rgb(var(--rose-400) / <alpha-value>)",
          500: "rgb(var(--rose-500) / <alpha-value>)",
          600: "rgb(var(--rose-600) / <alpha-value>)",
          700: "rgb(var(--rose-700) / <alpha-value>)",
          800: "rgb(var(--rose-800) / <alpha-value>)",
        },
      },
      fontFamily: {
        sans: [
          "system-ui",
          "-apple-system",
          "BlinkMacSystemFont",
          "Segoe UI",
          "Roboto",
          "Helvetica Neue",
          "Arial",
          "sans-serif",
        ],
      },
      boxShadow: {
        glow: "0 0 40px -10px rgba(132, 89, 107, 0.6)",
      },
    },
  },
  plugins: [],
};
