"""Generate and validate the expected frequency response of a continuous SISO system."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from pypdf import PdfReader
from scipy import signal


def oscillator(mass, damping, stiffness, cubic, equilibrium=0):
    """Jacobian of m*q'' + b*q' + k*q + a*q^3 = u about a static equilibrium."""
    m, b, k, a, q = map(float, (mass, damping, stiffness, cubic, equilibrium))
    if m <= 0 or not np.isfinite([m, b, k, a, q]).all():
        raise ValueError("Expected finite parameters and positive mass")
    u = k*q + a*q**3
    model = dict(A=[[0, 1], [-(k+3*a*q*q)/m, -b/m]], B=[0, 1/m], C=[1, 0], D=0,
                 title="Linearised oscillator", label="Displacement q",
                 notes=f"m q'' + b q' + k q + a q^3 = u. m={m:g}, b={b:g}, k={k:g}, a={a:g}. "
                       f"Equilibrium q={q:g}, velocity=0, u={u:g}. Local stiffness k + 3 a q^2.")
    definitions = f"""m = {m!r}; b = {b!r}; k = {k!r}; a = {a!r}; q0 = {q!r};
u0 = k*q0 + a*q0^3;
f = @(x,u) [x(2); (u - b*x(2) - k*x(1) - a*x(1)^3)/m];
assert(norm(f([q0;0],u0)) < 1e-9*(1+abs(u0)/m));
% Jacobians at x = [q0; 0], u = u0, y = displacement
A = [0 1; -(k+3*a*q0^2)/m -b/m];
B = [0; 1/m]; C = [1 0]; D = 0;"""
    return model, definitions


def matlab_source(a, b, c, d, num, den, lo, hi, notes, definitions):
    def matrix(x):
        return "[" + "; ".join(" ".join(format(v, ".17g") for v in row)
                               for row in np.atleast_2d(x)) + "]"
    if not definitions:
        definitions = f"A = {matrix(a)}; B = {matrix(b)}; C = {matrix(c)}; D = {d!r};"
    comment = " ".join(notes.splitlines())
    return f"""%% Continuous SISO linearisation (Control System Toolbox)
% {comment}
{definitions}
sys = ss(A,B,C,D);
G = tf(sys);
disp(G);
disp('Poles'); disp(pole(G));
w = logspace({lo:.17g}, {hi:.17g}, 801);
% Compare both MATLAB models to the independent polynomial from SciPy
H = reshape(freqresp(sys,w),1,[]);
Htf = reshape(freqresp(G,w),1,[]);
reference = polyval({matrix(num)},1i*w) ./ polyval({matrix(den)},1i*w);
tol = 1e-9 + 1e-7*abs(reference);
assert(all(abs(H-reference) <= tol) && all(abs(Htf-reference) <= tol));
figure;
bode(G,w);
grid on;
"""


def build(A, B, C, D, output, label="y", title="Frequency response", notes="", matlab=None, _definitions=""):
    a = np.asarray(A, float)
    n = len(a)
    b = np.asarray(B, float).reshape(n, 1)
    c = np.asarray(C, float).reshape(1, n)
    d = float(D)
    if a.shape != (n, n) or not 1 <= n <= 32:
        raise ValueError("A must be square with 1–32 states")
    num, den = signal.ss2tf(a, b, c, d)
    num = num[0]
    num[abs(num) < 1e-12 * max(abs(num))] = 0
    num = np.trim_zeros(num, "f")
    if not len(num):
        raise ValueError("Zero response")
    poles = np.linalg.eigvals(a)
    scale = abs(poles[abs(poles) > 1e-10])
    lo, hi = (np.log10(scale.min())-2, np.log10(scale.max())+2) if scale.size else (-2, 2)
    w = np.logspace(lo, hi, 801)
    direct = np.array([(c @ np.linalg.solve(1j*x*np.eye(n)-a, b)).item()+d for x in w])
    rational = np.polyval(num, 1j*w) / np.polyval(den, 1j*w)
    if not np.all(np.isfinite(direct)) or not np.allclose(direct, rational, rtol=1e-7, atol=1e-9):
        raise ValueError("State-space and polynomial responses disagree")
    if matlab is not None:
        if Path(matlab).suffix != ".m" or Path(matlab).resolve() == Path(output).resolve():
            raise ValueError("Expected a separate .m path")
        Path(matlab).write_text(matlab_source(a, b, c, d, num, den, lo, hi, notes, _definitions), encoding="utf-8")
    mag = 20*np.log10(np.maximum(abs(direct), 1e-15))
    phase = np.unwrap(np.angle(direct))*180/np.pi
    fig = plt.figure(figsize=(8.27, 11.69))
    fig.text(.10, .925, title[:56], fontsize=18, weight="bold", color="#163447")
    fig.text(.10, .884, f"Output: {label}   /   Expected response · continuous time", fontsize=11)
    import textwrap
    fig.text(.10, .85, "\n".join(textwrap.wrap(notes, 84)[:3]), fontsize=9, va="top")
    fmt = lambda x: np.array2string(x, precision=6, max_line_width=76)
    fig.text(.10, .765, "Numerator    " + fmt(num) + "\nDenominator  " + fmt(den),
             family="monospace", fontsize=9, va="top")
    for pos, values, ylabel in [(.435, mag, "Magnitude [dB]"), (.145, phase, "Phase [deg]")]:
        ax = fig.add_axes([.14, pos, .76, .235])
        ax.semilogx(w, values, color="#126886", lw=1.8)
        ax.grid(True, which="both", alpha=.21)
        ax.set_ylabel(ylabel)
        if pos < .4:
            ax.set_xlabel("Angular frequency [rad/s]")
    fig.text(.10, .042, "Checked at 801 frequencies · SciPy state space vs. transfer function · MATLAB not executed", fontsize=8)
    fig.savefig(output, metadata={"Title": title})
    plt.close(fig)
    pages = PdfReader(output).pages
    if len(pages) != 1 or "Magnitude" not in pages[0].extract_text():
        raise ValueError("Unreadable PDF")
    return {"num": num.tolist(), "den": den.tolist(), "poles": [str(p) for p in poles],
            "samples": len(w), "max_error": float(max(abs(direct-rational)))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("system", help="JSON object with A, B, C, D and optional label, title, notes")
    parser.add_argument("output", type=Path)
    parser.add_argument("--matlab", type=Path)
    parser.add_argument("--oscillator", action="store_true", help="Use mass, damping, stiffness, cubic and optional equilibrium")
    args = parser.parse_args()
    system = json.loads(args.system)
    if "_definitions" in system:
        parser.error("Reserved field")
    definitions = ""
    if args.oscillator:
        system, definitions = oscillator(**system)
    print(json.dumps(build(**system, output=args.output, matlab=args.matlab, _definitions=definitions)))
