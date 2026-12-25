# Security

## Report a weakness

Please do not describe it in a public issue or pull request.

1. Open the [Security page](https://github.com/JoaoHFerreira/data_stack/security) of this repository and choose **Report a vulnerability**.
   Only the maintainers can read what you write there.
2. Is that button not there? Open an [issue](https://github.com/JoaoHFerreira/data_stack/issues) that only says that you found a
   weakness and want to report it in private, without any detail.

Say which file or image it is about, how to repeat it, and what somebody could do with it.

This project has one maintainer and promises no time for an answer. Only the newest state of `main` gets repairs.

## What is known

- The passwords for a laptop are public on purpose: in the files `values-local.yaml`, in the demo, in the tests, and of the first user of the
  Airflow chart. They must never be used on a computer that others can reach.
- Weaknesses in base images that we accept for a time are in [ci/trivyignore](ci/trivyignore), each with a reason and an end date.
- Open points about security and personal data are in [docs/GAPS.md](docs/GAPS.md).
