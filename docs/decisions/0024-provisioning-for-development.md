# 0024 — Setting the robot up on a developer's own cloud, without Bluetooth

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

A robot joins an account through set-up: the owner's app reaches it over Bluetooth LE, proves that a person stands beside it with the code on its screen, and relays its registration to the cloud ([ADR-0015](0015-set-up.md), [set-up](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/setup/README.md)). A developer who runs the robot's software with simulated hardware, `ai-cloud` and `ai-app` on one computer has no way through it: the robot's Bluetooth adapter is BlueZ, on Linux only, and an emulated phone has no Bluetooth to reach it. They need the robot in a test person's home, linked as after set-up, so that the app shows it and the cloud talks to it.

`ai-cloud`'s development environment signs test people in without Google or Apple: `POST /app/v1/development/id-tokens` gives an ID token for a name and an email, which the app exchanges as any other. A cloud in production has no such endpoint, answers `404`, and refuses that provider's tokens ([the app API](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/app/README.md#development), Development).

What other products give developers (read 2026-12-03):
- **AWS IoT Greengrass V2:** the device's own installer, the same `Greengrass.jar` run with `--provision true`, registers the device: "To set up a device quickly, the installer can provision the AWS IoT thing, AWS IoT thing group, IAM role, and AWS IoT role alias", and "If the thing doesn't exist, the installer creates it". It "requires AWS credentials to provision these resources", and "doesn't save or store your credentials"; manual provisioning is there for those who want fewer permissions on the device ([quick installation](https://docs.aws.amazon.com/greengrass/v2/developerguide/quick-installation.html)).
- **Matter's chip-tool**, "a Matter controller implementation that allows to commission a Matter device into the network", plays the phone's part for developers, over Bluetooth or `pairing onnetwork <node_id> <pin_code>` for a device already on the network. It still needs the device's setup PIN code, "a 27-bit value used to authenticate the device" ([chip-tool guide](https://project-chip.github.io/connectedhomeip-doc/development_controllers/chip-tool/chip_tool_guide.html)).
- **git** puts the options of the program before its command, and the command's own after it: `git [--version] [--help] [-C <path>] … <command> [<args>]` (`git --help`, git 2.54.0).

## Decision

**`ai-robot provision`, a command of the robot's own program, plays the owner's app against a developer's own cloud.** As Greengrass's installer, it runs where the robot runs, with the robot's configuration, and registers it. Its code is `software/src/ai_robot/provision.py`; the program's options, such as `--profile`, come before the command, as git's do.

It takes the app's path through the app API 1.10, and the robot's through set-up:
1. signs a test person in with the development provider, by their email and name: a nonce, the provider's ID token, then the exchange, as the app does;
2. finds the person's home of the name given, reading their homes page by page, or creates it with the time zone and languages given; two of that name are refused;
3. takes a challenge, has the robot's identity sign its registration for the server that the challenge names (the function set-up uses), keeps the binding as set-up does (that server, not bound), and relays the registration with an `Idempotency-Key`;
4. signs out, whatever happened.

The robot, started afterwards, asks that server for its token, and is bound once it gets one, as after set-up.

It leaves out set-up's `configure`: the robot keeps the languages and time zone of its own configuration and settings, and tells the cloud them in its `hello`, as any robot does. Set-up's `configure` reaches the running robot, whose `system` module sets the time zone through its port and keeps, of the home's languages, those it speaks, as its owner's choice; the command runs while the robot is stopped. A developer sets them where the rest of the robot's configuration is: `[modules.system] languages`, `[ports.time_zone.sim] zone`, or the screen's settings.

**What it refuses**, so that it is never a way around set-up:
- **any sign-in but the development provider's.** It takes no token, password or code of any kind, so it can act only on a cloud that signs anyone in: one in development. A cloud in production answers `404`, which the command reports as a cloud without the development sign-in.
- **keeping a credential.** Its tokens stay in memory, and it revokes its session as it ends, as Greengrass's installer stores none.
- **a robot already bound.** A robot passes to another owner only through the factory reset on its screen ([ADR-0022](0022-a-removed-robot-keeps-its-data.md), [ADR-0023](0023-factory-reset.md), PROV-4), as set-up stays closed to a bound robot.
- **a robot whose name the cloud would refuse** (1 to 100 characters, without control characters), before any request, as set-up's `info` gives it to the app.
- **an identity that fails,** to open or to sign, whatever its error, as set-up catches a TPM's.
- **a robot that could never use the registration:** an identity made afresh at each start, a binding kept in memory, or a simulated cloud. Each port says it (`Identity.lasting`, `BindingStore.lasting`, `Cloud.reaches_server`), so that the command asks the port, not the adapter's name.
- **addresses other than `https://`, or `http://` to this computer (SEC-1)**, for the cloud and for the server it gives devices, and every redirect. aiohttp 3.14.5 drops the `Authorization` header on a redirect to another origin, but sends the body again on a `307` or `308` (`ClientSession._request`, read 2026-12-03), and the exchange's body holds the person's ID token.
- **answers it cannot trust:** each is read up to 1 MiB, as JSON that every side can hold, and checked against the app API's schema, as the robot reads the token endpoint's. Its errors say the step, the status and the problem's code, with what to do, never a token and never the cloud's own text.

Its settings are `[provision]` in `config/base.toml`: the app's `client_id`, which the development sign-in takes, the session's label, the timeout of each request, and how many pages of homes it reads.

## Alternatives considered

| Alternative | Why not |
|---|---|
| A program of its own (a second console script, or a script in `tools/`) | Another entry point to install and keep in step with the robot's configuration, its ports and set-up's registration. Greengrass provisions with the same program that runs the device. |
| Take a token or a password (`--token`), as Greengrass takes AWS credentials | It would work against a cloud in production too, and skip set-up's proof that a person stands beside the robot. The development sign-in needs none. |
| Insert the device into `ai-cloud`'s database, with a command of the cloud | It skips the registration's proof and the app API, so the demo would not run the path that set-up takes, and it changes another repository. |
| Set-up's own protocol over the network, as chip-tool's `pairing onnetwork` | A second implementation of the app's half of set-up's secure session, in Python, to test and keep in step. What the cloud checks, the registration, is the same either way. Set-up carries Bluetooth LE only. |
| Give the robot the home's languages and time zone, as set-up's `configure` does | A second copy of the `system` module's rules, outside the running robot: the time zone through its port (on the Pi, the system's own), and the languages matched to those the robot speaks, kept as its owner's choice. The robot's locale is its own in the cloud link, which learns it from the robot's `hello`. |
| Save the binding as bound | Bound means that the cloud accepted the robot's token (set-up, The registration): the robot learns it when it first connects, as after set-up. |
| Refuse the robot's `pi` profile, or its TPM identity | A shell as the robot's user can already sign with its key. The cloud decides who may register: only one in development lets the command in. |

## Consequences

- Positive: the robot, `ai-cloud` and `ai-app` run together on one computer, without Bluetooth or a phone. The robot links as after set-up, and the cloud checks a real registration.
- Positive: nothing in it works against a cloud in production, which has no development provider.
- Negative / accepted trade-offs: the command is a second client of the app API, in Python, to keep in step with its versions. Its tests check what it sends and reads against the schema that `platform/` pins.
- Negative / accepted trade-offs: the robot keeps its own languages and time zone, not the home's, until its developer sets them.
- Negative / accepted trade-offs: it needs a shell as the robot's user. The app shows the robot only to the test person whose email the command took, signed in with the development sign-in.

## References

- [The app API](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/app/README.md) 1.10: Development, The exchange, Signing out, Homes, Adding a device
- [Set-up](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/setup/README.md): The registration
- [AWS IoT Greengrass V2: install with automatic resource provisioning](https://docs.aws.amazon.com/greengrass/v2/developerguide/quick-installation.html), read 2026-12-03
- [Matter chip-tool guide](https://project-chip.github.io/connectedhomeip-doc/development_controllers/chip-tool/chip_tool_guide.html), read 2026-12-03
- git 2.54.0, `git --help`, read 2026-12-03
