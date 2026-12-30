# OpenSteuerAuszug

A Python package for generating Swiss tax statements (Steuerauszüge) from the statements of brokers that don't support it, e.g. mostly foreign ones.
This goal is to eliminate tedious and error prone manual typing into the tax software.

## Disclaimer

- The package is not formally audited
- the main focus is on getting core transaction and interest data.
- These need to be verified by the user before submitting with the tax return
- Tax values are computed best effort for informational purpose (the main Tax software should be able to compute it from the core transaction data.
- The [standalone web app](docs/webapp.md)'s browser wizard is a separate, mostly AI-coded UI layer and has seen much less real-world testing than the Python/CLI version. Prefer the CLI if you can install it.

For more information on required due diligence see the the user guide.

## Usage

### Main usage case: Generating Steuerauszug from Broker Data

After installing, use the [User Guide](docs/user_guide.md) as the main
walkthrough. It covers quick start, preparation steps, broker data export,
and complete command examples.

#### Easy usage with Docker

Instead of installing python and the dependencies, you can install [Docker](https://docs.docker.com/engine/install/). It makes the usage much easier and requires minimal knowledge of programming languages and their ecosystem.

After installing Docker, go into the ``./docker`` directory in this project within your terminal, optionally create a config.toml file (check [User Guide](docs/user_guide.md) if you need one) and put it into the `./docker/data/` directory. Create the directory if it doesn't exist.

Now generate the data from your broker. Check the usage guide for details. Rename the xml file to ``input.xml`` and put it into the `./docker/data/` directory. Now you should have the following files in the `./docker/data/` directory.

Open the ``./docker/docker-compose.yml`` file (or ``docker-compose.yml`` once you are in the ``./docker`` directory) and configure it to your needs. Adjust the year, change the importer if you need to, and optionally pass some additional arguments to the tool.

Now run the following command in your terminal within the ``./docker`` directory to start the docker container and generate the PDF:

```bash
docker compose up --build
```

The PDF will be generated in the `./docker/data/` directory and will be named ``tax_statement_<YEAR>.pdf``.

### Verifying an Existing Steuerauszug

The tool can also be used to cross check and existing existing Steuerauszug (eCH-0196 XML). See See [verify instructions](docs/verify_existing.md).

### Appending Additional Documents

You can attach original broker statements or other supporting documents to the generated PDF using `--pre-amble` and `--post-amble` options. See the [User Guide](docs/user_guide.md#appending-additional-documents) for details.

## Features

- Import broker data provide transaction and position data in [ECH-0196](https://www.ech.ch/de/ech/ech-0196/2.2.0) compliant format.
- Perform simple tax approximations for informational purposes.
- Cross verify calculations against existing E-Steuerauszug data
- Create standardized formatted PDF that can be imported into Tax Software. 
- Append original supporting documents to the final PDF.

## Sample Output

Below are previews from a sample Steuerauszug generated from the [VT and Chill](tests/samples/import/ibkr/vtandchill_2025.xml) IBKR test data.

| Summary page (p.1) | Stock table (p.3) |
|---|---|
| ![Summary page](docs/sample_summary_page.png) | ![Stock table](docs/sample_stock_table_page.png) |

[📄 Download full sample PDF](docs/sample_output.pdf)

[📄 Download full sample ECH-0196 XML](docs/sample_output.xml)

## Supported Brokers

For now the focus is on brokers / banks that the author has 

- Charles Schwab (main trading account and Equity Awards)
- Interactive Brokers

Thanks to community contributions we also support

- DEGIRO (contributed by [@manuelgr0](https://github.com/manuelgr0), with multilingual support by [@dalpozz](https://github.com/dalpozz) and [@VincentBlondeau](https://github.com/VincentBlondeau))
- Morgan Stanley StockPlan Connect (experimental; Alphabet GSUs, contributed by [@cosmincc](https://github.com/cosmincc); see the [MSSB importer guide](docs/importer_mssb.md))

Additionally we can recalculate and verify any existing steuerauszug (this is mostly to increase confidence in the software itself)

## Related work and alternatives

[Datalevel](https://www.datalevel.ch/en/) offers a very [similar solution for IBKR](https://www.datalevel.ch/en/loesungen) as a paid service (reasonable yearly flat fee). It is a SaaS solution that requires online access to the flex API for your account. They are from the Swiss banking ecosystem so they use the shared Java rendering libraries which makes things look a bit more standard. They suffer from of the same issues as well, like this project they are not actually the official bank. If you need no hassle, this could be it.

[zh-tax-csv-import](https://github.com/stefanloerwald/zh-tax-csv-import) is a chrome extension also imports Schwab and Interactive Broker statements, but then fills in directly on the tax forms. This is less clean and more brittle, but once done the Tax office sees no difference to manual entry. As an upside the tax declaration remains an authoritative list of all your investments and accounts. 

Agentic browsers are getting very close just be able to do the above all by themselves.

The [EWV](https://www.ewv-ete.ch/de/ewv-ete/) and SSK publish a [shared set of tools](https://forum.mustachianpost.com/t/programmatic-tax-return/11908/69) that is even referenced in the spec. This used to available online, but is now locked down to a cabal of banks and tax officials. Inquiring minds however have noticed that the JAR is [included in nearly every offline official Tax software](https://mkiesel.ch/posts/swiss-tax-adventures-1/). It includes an official sample renderer for the PDF version given an XML file, so you could also use that instead of the python renderer. It will look a bit more official. I wasn't aware this existed and had to reconstruct from scratch as well as fix a lot of the python PDF417 libraries. The spec refers to the library as open source but non of these actually include the source.

## Installation

### Standalone web app (no installation)

OpenSteuerAuszug also runs as a **single HTML page in your browser** — open
**<https://vroonhof.github.io/opensteuerauszug/>** and a wizard guides you
through the steps (or save the page locally and open it from disk). Your
financial data never leaves your computer. See the
[web app guide](docs/webapp.md) for details.

### Quick install (recommended for users)


# One-time install of the CLI via uv
```console 
uv tool install --from git+https://github.com/vroonhof/opensteuerauszug.git opensteuerauszug

# Then run normally (without pixi, or after . ./scripts/setup_pixi.sh)
opensteuerauszug --help
```

Install `uv` first: https://docs.astral.sh/uv/getting-started/installation/

`uv` can also install/manage Python for you, so you usually do not need a
separate Python setup step.

For one-off runs without installing the tool, you can also use:

```console
uv run --with git+https://github.com/vroonhof/opensteuerauszug.git opensteuerauszug --help
```

Then continue with the [User Guide](docs/user_guide.md).

### Development install [option 1] (contributors: using uv)

For development and tests, install from source:

```console
git clone https://github.com/vroonhof/opensteuerauszug.git
cd opensteuerauszug
uv sync --locked --extra dev
```
### Development install [option 2] (contributors: using [pixi](https://pixi.prefix.dev/latest/))
```console
git clone https://github.com/vroonhof/opensteuerauszug.git
cd opensteuerauszug
. ./scripts/setup_pixi.sh
```

### Verifying the generated XML

When you export the final XML using `--xml-output`, you can validate it
against the official eCH-0196 schema with common XML tools.  Examples:

```bash
# Using libxml2
xmllint --noout --schema specs/eCH-0196-2-2.xsd output.xml

# Using a Java based validator (Jing)
java -jar jing.jar specs/eCH-0196-2-2.xsd output.xml
```

## Scripts and Tools

This project includes various scripts for data processing, testing, and utility tasks.
For detailed documentation on available scripts, including the Kursliste filtering tool, see the [Scripts Readme](scripts/README.md).

## Development

### Setup

To set up the locked development environment with uv:

```bash
uv sync --locked --extra dev
```

To set up the development environment (pixi):

```bash
. ./setup_pixi.sh
```

### Testing

```console
uv run --locked --extra dev pytest tests/
```

To update all dependencies and regenerate both the uv-specific and standard
PEP 751 lock files:

```console
./scripts/update_lockfiles.sh --upgrade
```

If the environment variable `EXTRA_SAMPLE_DIR` points to a directory with XML files these are validated as part of a set of integration sets. See the [verify](docs/verify_existing.md) documentation for how to invoke that manually.

### Developer Scripts

This project includes utility scripts for development and data management. For detailed information on these scripts, please see the [Scripts Documentation](scripts/README.md).


### Code quality and AI usage.

This project exists in part for me to try out AI based coding outside of $WORKPLACE to try out various tools. As a result code quality and style is inconsistent and contains various AIisms. Code has been cleaned-up, reviewed, and controlled by me where it matters.

That said all mistakes, hallucinations etc are probably mine.

The [standalone web app](docs/webapp.md) is a particularly heavy case: the browser-side
wizard (`web/app_template.html` and its JS) is mostly AI-generated and has had far less
real-world exercise than the core library and CLI. Treat it as more experimental.

## Related projects

- https://github.com/stefanloerwald/zh-tax-csv-import : if you want an
  automated import that controls PrivateTax directly. It is more hacky but leaves no trace for the tax office to be confused about.
- https://github.com/BrunoEberhard/open-ech-taxstatement : An old project I only discovered later that contains a model defintion of the Tax data targeting Java. The author has since left the Swis open data efforts.
- https://github.com/KapJI/capital-gains-calculator : UK Capital Gains Tax calculator
  supporting Charles Schwab, Interactive Brokers, and others. Thanks to
  [@KapJI](https://github.com/KapJI) and contributors for the comprehensive Schwab
  transaction type coverage and sample data that helped improve our importer. Their
  test data serves as a useful source of example inputs for many importers.


## Acknowledgements

Many thanks to everyone who has tested this tool with their own data and contributed fixes and improvements.

Special thanks to [@pet-zh](https://github.com/pet-zh), whose extensive real-world testing and numerous fixes have made the output significantly more polished and reliable.

The DEGIRO importer is a community effort: contributed by [@manuelgr0](https://github.com/manuelgr0), with multilingual support by [@dalpozz](https://github.com/dalpozz) and improved French support plus test data by [@VincentBlondeau](https://github.com/VincentBlondeau).

## License

See [LICENSE](LICENSE) file.

Though I am not formally requiring it to keep things simple, I would prefer if you dropped me a line if this package being used or included in other software or other service (e.g. if you are financial service provider).
