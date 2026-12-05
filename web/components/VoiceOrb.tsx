"use client";
import { useEffect, useRef } from "react";

// Abstract animated voice orb (WebGL): a soft sphere of flowing, domain-warped colour fields. The palette follows
// the call state and the surface swells and ripples with the live audio level while the assistant speaks.

export type OrbState = "idle" | "listening" | "thinking" | "speaking" | "paused" | "unsupported";

const PALETTES: Record<OrbState, [string, string, string, number]> = {
  // [highlight, mid, deep, swirl speed]
  idle: ["#f4f4f7", "#9a9aa3", "#2a2a31", 0.25],
  paused: ["#d9d9de", "#6e6e76", "#1f1f24", 0.15],
  unsupported: ["#c7c7cc", "#5a5a60", "#1c1c20", 0.1],
  listening: ["#b9f3ff", "#3aa0ff", "#1b2a8a", 0.55],
  thinking: ["#f0c8ff", "#8b5cf6", "#25105e", 1.2],
  speaking: ["#eafff8", "#2dd4bf", "#0b4f4a", 0.8],
};

const hex = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);

const VERT = `attribute vec2 p; void main(){ gl_Position = vec4(p, 0.0, 1.0); }`;
const FRAG = `
precision mediump float;
uniform vec2 u_res; uniform float u_t; uniform float u_level; uniform float u_speed;
uniform vec3 u_c1; uniform vec3 u_c2; uniform vec3 u_c3;
float h(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float n(vec2 p){ vec2 i = floor(p), f = fract(p); f = f*f*(3.0-2.0*f);
  return mix(mix(h(i), h(i+vec2(1,0)), f.x), mix(h(i+vec2(0,1)), h(i+vec2(1,1)), f.x), f.y); }
float fbm(vec2 p){ float v = 0.0, a = 0.55; for (int i = 0; i < 3; i++){ v += a*n(p); p = p*1.9 + 7.1; a *= 0.45; } return v; }
void main(){
  vec2 uv = (gl_FragCoord.xy - 0.5*u_res) / min(u_res.x, u_res.y);
  float t = u_t * u_speed;
  float ang = atan(uv.y, uv.x);
  float r = length(uv);
  // the rim breathes and ripples with the voice
  float rim = 0.40 + 0.006*sin(u_t*1.3) + u_level*0.03*(0.7 + 0.3*sin(ang*3.0 + u_t*5.0));
  // domain-warped flow inside the sphere
  // large, slow, silky colour fields (few octaves, low frequency, wide blends)
  vec2 q = uv*1.25;
  vec2 w = vec2(fbm(q + vec2(t*0.6, -t*0.4)), fbm(q + vec2(-t*0.35, t*0.5) + 3.7));
  float f = fbm(q + 1.4*w + vec2(0.0, t*0.25) + u_level*0.9*w);
  vec2 dir = vec2(cos(t*0.7), sin(t*0.7));
  float g = 0.5 + 0.5*sin(dot(uv, dir)*4.0 + f*3.5 + t);        // soft drifting band (no pinch point)
  vec3 col = mix(u_c3, u_c2, smoothstep(0.15, 0.85, f*0.8 + g*0.35));
  col = mix(col, u_c1, smoothstep(0.45, 1.05, f + 0.3*g + 0.2*(uv.y + 0.4)));
  // soft 3D shading: light from the top left, darker towards the rim
  float z = sqrt(max(0.0, 1.0 - (r/rim)*(r/rim)));
  col *= 0.7 + 0.4*z;
  col += pow(max(0.0, 1.0 - length(uv - vec2(-0.12, 0.14)*rim/0.4)/(rim*0.9)), 3.0) * 0.35 * u_c1;
  float edge = smoothstep(rim, rim - 0.012, r);
  float glow = exp(-max(0.0, r - rim) * 18.0) * (0.25 + 0.5*u_level);
  vec3 outc = col*edge + u_c2*glow*(1.0 - edge);
  gl_FragColor = vec4(outc, max(edge, glow*(1.0 - edge)));
}`;

export function VoiceOrb({ state, size, level }: { state: OrbState; size: number; level?: () => number }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  stateRef.current = state;
  const levelRef = useRef(level);
  levelRef.current = level;
  const fallback = useRef(false);

  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const gl = el.getContext("webgl", { premultipliedAlpha: false, antialias: true, alpha: true });
    if (!gl) {
      fallback.current = true;
      el.parentElement?.classList.add("orb-css");
      return;
    }
    const sh = (type: number, src: string) => {
      const s = gl.createShader(type)!;
      gl.shaderSource(s, src);
      gl.compileShader(s);
      return s;
    };
    const prog = gl.createProgram()!;
    gl.attachShader(prog, sh(gl.VERTEX_SHADER, VERT));
    gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FRAG));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      el.parentElement?.classList.add("orb-css");
      return;
    }
    gl.useProgram(prog);
    const b = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, "p");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    const u = (n: string) => gl.getUniformLocation(prog, n);
    const U = { res: u("u_res"), t: u("u_t"), level: u("u_level"), speed: u("u_speed"), c1: u("u_c1"), c2: u("u_c2"), c3: u("u_c3") };

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    el.width = Math.round(size * dpr);
    el.height = Math.round(size * dpr);
    gl.viewport(0, 0, el.width, el.height);

    // palette eases between states instead of jumping
    const cur = (PALETTES[stateRef.current].slice(0, 3) as string[]).map(hex);
    let speed = PALETTES[stateRef.current][3];
    let lvl = 0;
    let raf = 0;
    const t0 = performance.now();
    // the small corner orb doesn't need 60 fps; nothing animates while a panel is dragged
    const minStep = size <= 80 ? 1000 / 20 : 0;
    let lastDraw = 0;
    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      if (document.hidden || document.body.classList.contains("ws-dragging") || now - lastDraw < minStep) return;
      lastDraw = now;
      const target = PALETTES[stateRef.current];
      for (let i = 0; i < 3; i++) {
        const tc = hex(target[i] as string);
        for (let k = 0; k < 3; k++) cur[i][k] += (tc[k] - cur[i][k]) * 0.06;
      }
      speed += (target[3] - speed) * 0.05;
      const st = stateRef.current;
      const raw = levelRef.current?.() ?? 0;
      const synthetic = st === "listening" ? 0.18 + 0.12 * Math.sin(now / 260) : st === "thinking" ? 0.12 : 0;
      lvl += (Math.max(raw, synthetic) - lvl) * 0.25;
      gl.uniform2f(U.res, el.width, el.height);
      gl.uniform1f(U.t, (now - t0) / 1000);
      gl.uniform1f(U.level, lvl);
      gl.uniform1f(U.speed, speed);
      gl.uniform3fv(U.c1, cur[0]);
      gl.uniform3fv(U.c2, cur[1]);
      gl.uniform3fv(U.c3, cur[2]);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    };
    raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf);
      gl.getExtension("WEBGL_lose_context")?.loseContext();
    };
  }, [size]);

  const [c1, c2, c3] = PALETTES[state];
  return (
    <span className={`orb orb-${state}`} style={{ width: size, height: size, ["--o1" as string]: c1, ["--o2" as string]: c2, ["--o3" as string]: c3 }}>
      <canvas ref={canvas} style={{ width: size, height: size }} aria-hidden />
    </span>
  );
}
