# Security Policy

LIMA is a fork of the [Gigi social robot platform](https://github.com/gogordon-iu/gigi) and handles information about real students (FERPA applies). We take security, student privacy, and the physical safety of the robot seriously.

## What is supported

LIMA is a research prototype (INFO-I 440, fall 2026). Only the latest code on `main` is maintained; there are no versioned security releases.

## Known limitations (no need to report)

These are documented and must be resolved before LIMA is used with real students:

- The web page uses plain HTTP on the local network, with local passwords instead of IU login.
- The student web page trusts the name a student types.
- Urgent flags notify nobody automatically.

## Reporting a problem

Please report anything else, for example:
- a way to read or change student notes without logging in
- a credential or student data committed to the repository
- the robot giving harmful advice
- a motor moving without calibration

Use the right channel:

1. **Don't open a public GitHub issue**, and don't include real student information in your report.
2. **LIMA-specific problems** (the mentor features, the LIMA web app, check-ins, student data): report them privately to the LIMA maintainers. Use GitHub's private vulnerability reporting on this repository (**Security** tab, **Report a vulnerability**), or contact the repository owner, [MaryGaney](https://github.com/MaryGaney).
3. **Gigi platform problems** (the Bluetooth daemon, robot image, motors, hearing): report them upstream under [Gigi's security policy](https://github.com/gogordon-iu/gigi/blob/main/SECURITY.md).
4. Include:
   - what kind of issue it is
   - the affected files or features
   - how to reproduce it
   - its possible impact on students' data or safety

We will acknowledge reports as quickly as we can during the semester and tell you what we plan to do about them.
