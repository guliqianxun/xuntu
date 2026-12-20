import { useId, type ReactNode } from 'react';
import type { BookDepth, CartSize } from './xunzhi-growth';
import './XunzhiFigure.css';

/**
 * 寻之 and its cart: the one place their look is drawn. A horse pulling a cart of books, in the
 * ink-wash way of the design sketch (a placeholder: the finished drawing replaces this file).
 * Callers pass only what the picture shows; ink is `currentColor`, paper the surface it sits on,
 * vermilion the 朱批 red and gold the star of the app icon, so every theme colours it.
 */

const INK = 'currentColor';
const PAPER = 'var(--surface)';
const GOLD = 'var(--brand-spark)';
const RED = 'var(--zhu)';
const GROUND = 208;
/** The shelves of the library cart hold this many books when full. */
export const LIBRARY_FULL = 60;
const LIBRARY_ROW = 20;

type Tone = 'ink' | 'mid' | 'paper' | 'red';
/** A spine's tone is how deep its document was read: 读过 light, 记过 ink, 综合判断 vermilion. */
const TONE: Record<BookDepth, Tone> = { read: 'paper', noted: 'ink', synthesized: 'red' };

const shape = (d: string, opacity = 1, fill = INK) => (
  <path d={d} fill={fill} fillOpacity={opacity} />
);
const line = (d: string, width: number, opacity = 1, color = INK) => (
  <path
    d={d}
    fill="none"
    stroke={color}
    strokeOpacity={opacity}
    strokeWidth={width}
    strokeLinecap="round"
    strokeLinejoin="round"
  />
);
const dot = (x: number, y: number, r: number, fill = INK, opacity = 1) => (
  <circle cx={x} cy={y} r={r} fill={fill} fillOpacity={opacity} />
);

function starPoints(cx: number, cy: number, r: number): string {
  const k = 0.27;
  const points = [
    [cx, cy - r],
    [cx + r * k, cy - r * k],
    [cx + r, cy],
    [cx + r * k, cy + r * k],
    [cx, cy + r],
    [cx - r * k, cy + r * k],
    [cx - r, cy],
    [cx - r * k, cy - r * k],
  ];
  return points.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
}

// ---- The horse: a small, sturdy pony in a few loaded strokes ------------------------------
const BODY =
  'M206 112C196 114 190 126 192 138C194 152 204 164 220 166C236 169 252 168 264 164' +
  'C278 160 290 150 290 136C290 124 282 114 268 110C248 104 222 106 206 112Z';
const NECK =
  'M256 114C262 92 280 72 298 60C306 62 312 70 314 80C306 92 300 108 294 126C284 134 268 130 256 114Z';
const HEAD =
  'M296 58C304 50 316 50 324 58C334 70 344 84 350 96C353 104 350 111 343 112C336 113 330 109 326 103' +
  'C316 99 304 90 298 80C294 72 293 64 296 58Z';
const EARS = 'M300 56L300 37L311 52Z';
const EAR_FAR = 'M308 54L313 38L320 52Z';
const FORELOCK = 'M299 54C308 53 317 59 319 68C313 64 306 62 299 63Z';
const MANE = 'M298 60C286 62 276 72 272 84C266 90 262 100 262 112C270 100 280 90 297 84Z';
const TAIL =
  'M196 122C182 118 170 130 166 148C162 166 166 184 172 197C176 182 178 164 186 150C190 142 196 136 201 132Z';
const LEG_NF = 'M266 150C265 164 268 176 269 184L269 200L278 200L278 184C280 176 282 164 282 150Z';
const LEG_NH =
  'M202 146C200 160 206 172 210 180C208 188 208 194 209 200L219 200C219 194 220 188 222 182C226 172 226 160 224 146Z';
const SADDLE = 'M234 108C244 103 258 105 263 111L263 137C254 140 243 140 234 137Z';

function Leg({
  d,
  hoof,
  dx = 0,
  opacity = 1,
}: {
  d: string;
  hoof: number;
  dx?: number;
  opacity?: number;
}) {
  return (
    <g transform={dx ? `translate(${dx} 0)` : undefined}>
      {shape(d, opacity)}
      {shape(`M${hoof} 199h12l1.5 7h-15Z`, Math.min(1, opacity + 0.15))}
    </g>
  );
}

function Horse({ resting, ink, dry }: { resting: boolean; ink: string; dry: string }) {
  const lowered = resting ? 'xz-nod is-lowered' : 'xz-nod';
  return (
    <>
      <g filter={`url(#${ink})`}>
        <g className="xz-leg xz-ff">
          <Leg d={LEG_NF} hoof={267} dx={-12} opacity={0.5} />
        </g>
        <g className="xz-leg xz-fh">
          <Leg d={LEG_NH} hoof={207} dx={13} opacity={0.5} />
        </g>
        <g className="xz-tail">{shape(TAIL, 0.7)}</g>
        {shape(BODY)}
        <ellipse cx="240" cy="157" rx="34" ry="8" fill={PAPER} fillOpacity=".12" />
        {shape(SADDLE, 0.9, RED)}
        {line('M238 112v22M259 112v22', 1.4, 0.45, PAPER)}
        <g className="xz-leg xz-nh">
          <Leg d={LEG_NH} hoof={207} />
        </g>
        <g className="xz-leg xz-nf">
          <Leg d={LEG_NF} hoof={267} />
        </g>
        <g className={lowered}>
          {shape(EAR_FAR, 0.6)}
          {shape(NECK)}
          {dot(311, 82, 12)}
          {shape(HEAD)}
          {shape(EARS)}
          {shape(MANE, 0.55)}
          {shape(FORELOCK)}
          <ellipse cx="344" cy="104" rx="6.5" ry="5" fill={PAPER} fillOpacity=".2" />
          {dot(346, 103, 1.5, PAPER, 0.7)}
          {line('M278 96C286 108 290 122 288 136', 3, 0.9, RED)}
          {resting ? (
            line('M315 73q5 4.5 10 0', 2.4, 0.9, PAPER)
          ) : (
            <>
              {dot(320, 72, 4.8, PAPER)}
              {dot(321.4, 71.4, 2.3)}
            </>
          )}
        </g>
      </g>
      <g filter={`url(#${dry})`}>
        <g className="xz-tail">{shape(TAIL, 0.5)}</g>
        <g className={lowered}>{shape(MANE, 0.6)}</g>
      </g>
    </>
  );
}

// ---- The cart: what is on it is the reader's own reading ----------------------------------
function Book({
  x,
  y,
  w,
  h,
  tone,
  rot = 0,
  stroke = 2.2,
}: {
  x: number;
  y: number;
  w: number;
  h: number;
  tone: Tone;
  rot?: number;
  stroke?: number;
}) {
  const [fill, opacity] = {
    ink: [INK, 0.92],
    mid: [INK, 0.4],
    paper: [PAPER, 1],
    red: [RED, 0.92],
  }[tone] as [string, number];
  return (
    <rect
      x={x}
      y={y}
      width={w}
      height={h}
      rx="1.6"
      fill={fill}
      fillOpacity={opacity}
      stroke={stroke ? INK : undefined}
      strokeWidth={stroke || undefined}
      transform={rot ? `rotate(${rot} ${x + w / 2} ${y + h})` : undefined}
    />
  );
}

function Scroll({ x, y, w, h = 9 }: { x: number; y: number; w: number; h?: number }) {
  return (
    <>
      <rect
        x={x}
        y={y}
        width={w}
        height={h}
        rx={h / 2}
        fill={PAPER}
        stroke={INK}
        strokeWidth="2.2"
      />
      {line(`M${x + w - 5} ${y + 1.5}v${h - 3}`, 1.6, 0.6)}
    </>
  );
}

function Lantern({ x, y, bright, glow }: { x: number; y: number; bright: number; glow: string }) {
  return (
    <>
      <circle
        cx={x}
        cy={y + 14}
        r={22 * bright + 8}
        fill={GOLD}
        fillOpacity={0.4 * bright}
        filter={`url(#${glow})`}
      />
      <g className="xz-lantern" style={{ transformOrigin: `${x}px ${y}px` }}>
        {line(`M${x} ${y}v6`, 2)}
        <rect
          x={x - 6}
          y={y + 6}
          width="12"
          height="15"
          rx="5"
          fill={GOLD}
          fillOpacity={0.35 + 0.6 * bright}
          stroke={INK}
          strokeWidth="2"
        />
      </g>
    </>
  );
}

/** `count` of the tones, spread over all of them, so the few drawn keep the mix of the many. */
export function sampleTones(books: BookDepth[], count: number): Tone[] {
  if (books.length <= count) return books.map((depth) => TONE[depth]);
  return Array.from(
    { length: count },
    (_, i) => TONE[books[Math.floor(((i + 0.5) * books.length) / count)]],
  );
}

/** How many books the large cart draws: six for six, twelve from twenty-nine up. */
export function largeCartBooks(count: number): number {
  return Math.round(6 + (Math.min(Math.max(count, 6), 29) - 6) * (6 / 23));
}

function SmallLoad({ books }: { books: BookDepth[] }) {
  // One book for each, up to five: three lying in a pile, then two standing beside it.
  const tones = sampleTones(books, 5);
  const lying = [
    { x: 70, y: 137, w: 46, h: 11 },
    { x: 74, y: 126, w: 40, h: 11 },
    { x: 68, y: 116, w: 44, h: 10 },
  ];
  const standing = [
    { x: 126, y: 118, w: 10, h: 30, rot: 0 },
    { x: 138, y: 114, w: 10, h: 34, rot: 7 },
  ];
  return (
    <>
      {tones.slice(0, 3).map((tone, i) => (
        <Book key={`l${i}`} {...lying[i]} tone={tone} />
      ))}
      {tones.slice(3).map((tone, i) => (
        <Book key={`s${i}`} {...standing[i]} tone={tone} />
      ))}
      {tones.length > 0 && line('M62 151C82 98 130 98 172 148', 1.8, 0.45)}
    </>
  );
}

function LargeLoad({ books }: { books: BookDepth[] }) {
  // Two piles that grow with the books, a scroll on top of each.
  const tones = sampleTones(books, largeCartBooks(books.length));
  const left = tones.filter((_, i) => i % 2 === 0);
  const right = tones.filter((_, i) => i % 2 === 1);
  const pile = (items: Tone[], x: number, width: number, key: string) =>
    items.map((tone, i) => (
      <Book
        key={`${key}${i}`}
        x={x + ((i * 3) % 7) - 3}
        y={137 - i * 10.5}
        w={width - ((i * 5) % 9)}
        h={10.5}
        tone={tone}
      />
    ));
  const top = (items: Tone[]) => 137 - items.length * 10.5;
  return (
    <>
      {pile(left, 62, 52, 'l')}
      {pile(right, 120, 46, 'r')}
      <Scroll x={68} y={top(left) + 1} w={38} />
      {right.length > 0 && <Scroll x={124} y={top(right) + 1} w={30} />}
      {line(`M56 152C76 ${top(left) - 14} 140 ${top(right) - 10} 174 148`, 1.8, 0.45)}
    </>
  );
}

function LibraryLoad({ books }: { books: BookDepth[] }) {
  // Three shelves of twenty, filled left to right and top to bottom, one spine a book: half full
  // when the cart first becomes a library at thirty.
  const shown = books.slice(0, LIBRARY_FULL).map((depth) => TONE[depth]);
  const rows = [
    [80, 98],
    [103, 122],
    [127, 146],
  ];
  const slot = 96 / LIBRARY_ROW;
  return (
    <>
      <rect x="58" y="76" width="112" height="72" fill={PAPER} stroke={INK} strokeWidth="4.5" />
      {shown.map((tone, i) => {
        const [top, floor] = rows[Math.floor(i / LIBRARY_ROW)];
        const h = floor - top - ((i * 5) % 7);
        return (
          <Book
            key={i}
            x={64.5 + (i % LIBRARY_ROW) * slot}
            y={floor - h}
            w={slot - 1.2}
            h={h}
            tone={tone}
            stroke={1.3}
          />
        );
      })}
      {line('M58 100h112M58 124h112', 3.2)}
      {shape(
        'M42 78C66 70 92 60 114 53C136 60 162 70 186 78C188 83 186 86 181 86L47 86C42 86 40 83 42 78Z',
      )}
      {line('M44 79C38 77 33 72 31 65M184 79C190 77 195 72 197 65', 4)}
      {dot(114, 50, 4.5)}
    </>
  );
}

function Cart({
  cart,
  books,
  resting,
  ids,
}: {
  cart: CartSize;
  books: BookDepth[];
  resting: boolean;
  ids: Record<'ink' | 'glow', string>;
}) {
  const bright = (resting ? 0.25 : 1) * { small: 0, large: 0.6, library: 1 }[cart];
  let load: ReactNode;
  let light: ReactNode = null;
  if (cart === 'small') {
    load = <SmallLoad books={books} />;
  } else if (cart === 'large') {
    load = <LargeLoad books={books} />;
    light = (
      <>
        {line('M56 129L50 92l-9 3', 3.2, 0.9)}
        <Lantern x={41} y={95} bright={bright} glow={ids.glow} />
      </>
    );
  } else {
    load = <LibraryLoad books={books} />;
    light = (
      <>
        <Lantern x={190} y={86} bright={bright} glow={ids.glow} />
        {!resting && <polygon points={starPoints(114, 30, 12)} fill={GOLD} />}
      </>
    );
  }
  return (
    <>
      <g filter={`url(#${ids.ink})`}>
        {shape('M50 150L176 146L178 157L52 161Z', 0.95)}
        {line('M170 147l2 -20M58 151l-2 -22', 4, 0.9)}
        {load}
        <circle
          cx="112"
          cy="178"
          r="29"
          fill={PAPER}
          fillOpacity=".55"
          stroke={INK}
          strokeWidth="7"
        />
        <g className="xz-spokes">
          {line('M112 152v52M86 178h52M93.6 159.6l36.8 36.8M130.4 159.6l-36.8 36.8', 3.2, 0.85)}
        </g>
        {dot(112, 178, 6.5)}
      </g>
      {light}
    </>
  );
}

/** The ink-wash filters, defined once for the figure and used by every stroke in it. */
function InkFilters({ ids }: { ids: Record<'ink' | 'wet' | 'dry' | 'glow', string> }) {
  const box = { filterUnits: 'userSpaceOnUse', x: -40, y: -40, width: 440, height: 320 } as const;
  return (
    <defs>
      <filter id={ids.ink} {...box}>
        <feTurbulence
          type="fractalNoise"
          baseFrequency="0.045"
          numOctaves={2}
          seed={3}
          result="n"
        />
        <feDisplacementMap
          in="SourceGraphic"
          in2="n"
          scale={5.5}
          xChannelSelector="R"
          yChannelSelector="G"
        />
        <feGaussianBlur stdDeviation={0.45} />
      </filter>
      <filter id={ids.wet} {...box}>
        <feTurbulence
          type="fractalNoise"
          baseFrequency="0.022"
          numOctaves={2}
          seed={11}
          result="n"
        />
        <feDisplacementMap
          in="SourceGraphic"
          in2="n"
          scale={14}
          xChannelSelector="R"
          yChannelSelector="G"
        />
        <feGaussianBlur stdDeviation={3.2} />
      </filter>
      <filter id={ids.dry} {...box}>
        <feTurbulence
          type="fractalNoise"
          baseFrequency="0.5 0.014"
          numOctaves={2}
          seed={8}
          result="n"
        />
        <feColorMatrix
          in="n"
          type="matrix"
          values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -3.4 2.1"
          result="m"
        />
        <feComposite in="SourceGraphic" in2="m" operator="in" result="s" />
        <feDisplacementMap in="s" in2="n" scale={4} xChannelSelector="R" yChannelSelector="G" />
      </filter>
      <filter id={ids.glow} filterUnits="userSpaceOnUse" x={-60} y={-60} width={480} height={360}>
        <feGaussianBlur stdDeviation={9} />
      </filter>
    </defs>
  );
}

/**
 * The horse and its cart. `books` are the spines on it, most recently read first; how many are
 * drawn follows how many there are. `walking` animates it (never with reduced motion); `resting`
 * lowers the head, closes the eye and dims the lantern.
 */
export function XunzhiCart({
  cart,
  books,
  resting = false,
  walking = false,
  width = 220,
}: {
  cart: CartSize;
  books: BookDepth[];
  resting?: boolean;
  walking?: boolean;
  width?: number;
}) {
  const id = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const ids = { ink: `${id}-ink`, wet: `${id}-wet`, dry: `${id}-dry`, glow: `${id}-glow` };
  const s = { small: 0.8, large: 0.9, library: 1 }[cart];
  const [px, py] = [244, GROUND];
  const [hx, hy] = [px + (240 - px) * s, py + (134 - py) * s]; // where the shaft meets the harness
  const moving = walking && !resting;
  return (
    <svg
      className={`xz-cart${moving ? ' is-walking' : ''}`}
      width={width}
      height={Math.round((width * 240) / 360)}
      viewBox="0 0 360 240"
      fill="none"
      aria-hidden="true"
      focusable="false"
      data-cart={cart}
    >
      <InkFilters ids={ids} />
      <ellipse
        cx="184"
        cy="211"
        rx="150"
        ry="5"
        fill={INK}
        fillOpacity=".1"
        filter={`url(#${ids.wet})`}
      />
      {moving && (
        <>
          <g className="xz-flecks">
            {Array.from({ length: 13 }, (_, i) =>
              line(`M${-20 + i * 47} ${216 + (i % 3) * 3}h${10 + (i % 2) * 6}`, 2.4, 0.22),
            ).map((item, i) => (
              <g key={i}>{item}</g>
            ))}
          </g>
          <g className="xz-dust">
            <circle
              cx="74"
              cy="202"
              r="7"
              fill={INK}
              fillOpacity=".22"
              filter={`url(#${ids.wet})`}
            />
          </g>
          <g className="xz-dust xz-late">
            <circle
              cx="58"
              cy="198"
              r="5"
              fill={INK}
              fillOpacity=".18"
              filter={`url(#${ids.wet})`}
            />
          </g>
        </>
      )}
      {resting && line('M330 208q-4 -12 -9 -16M338 208q0 -14 4 -19M346 208q4 -9 10 -12', 2.6, 0.4)}
      <g className="xz-cartbob">
        <Cart cart={cart} books={books} resting={resting} ids={ids} />
      </g>
      <g filter={`url(#${ids.ink})`}>
        {line(`M176 151L${hx.toFixed(1)} ${hy.toFixed(1)}`, 4.5, 0.85)}
      </g>
      <g className="xz-bob">
        <g transform={`translate(${px} ${py}) scale(${s}) translate(${-px} ${-py})`}>
          <Horse resting={resting} ink={ids.ink} dry={ids.dry} />
        </g>
      </g>
    </svg>
  );
}

/** 寻之 in the toolbar: the horse's head, flat, for 18px. The eye is a hole, not a paper dot. */
export function XunzhiHead({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 240 240"
      fill="none"
      aria-hidden="true"
      focusable="false"
      className="xunzhi-brand-mark xz-head"
    >
      <path
        fill="currentColor"
        fillRule="evenodd"
        d={
          'M64 222C60 160 80 96 126 54L138 18L160 50C186 68 204 96 212 128C216 142 214 156 204 166' +
          'C192 170 180 164 172 152C160 152 150 160 148 174C150 192 162 208 178 222Z' +
          'M176 94a10 10 0 1 0 -20 0a10 10 0 1 0 20 0Z'
        }
      />
    </svg>
  );
}
