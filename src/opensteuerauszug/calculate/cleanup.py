import re
from datetime import date, datetime, timedelta
from typing import List, Optional, Dict, Any, cast, get_args
from decimal import Decimal
import logging
from opensteuerauszug.model.ech0196 import (
    Security,
    SecurityTaxValue,
    TaxStatement,
    SecurityStock,
    Client,
    ClientNumber,
    CantonAbbreviation,
    LiabilityAccount,
    LiabilityAccountTaxValue,
    ListOfLiabilities,
    BankAccountName,
    LiabilityAccountPayment,
)
from opensteuerauszug.model.critical_warning import CriticalWarning, CriticalWarningCategory
from opensteuerauszug.util.sorting import (
    find_index_of_date,
    sort_security_stocks,
    sort_payments,
    sort_security_payments,
)
from opensteuerauszug.config.models import GeneralSettings
from opensteuerauszug.core.position_reconciler import PositionReconciler
from opensteuerauszug.core.organisation import compute_org_nr
from opensteuerauszug.render.translations import get_text, Language, DEFAULT_LANGUAGE

logger = logging.getLogger(__name__)


class CleanupCalculator:
    """
    Calculator responsible for initial cleanup tasks:
    1. Sorting payments and stock statements.
    2. Optionally filtering these entries to the specified tax period.
    3. Optionally enriching securities with missing ISIN/Valor from a provided map.
    4. Setting canton and client name from configuration if not already set.
    """

    def __init__(
        self,
        period_from: date,
        period_to: date,
        importer_name: str,
        identifier_map: Optional[Dict[str, Dict[str, Any]]] = None,
        enable_filtering: bool = True,
        override_org_nr: Optional[str] = None,
        config_settings: Optional[GeneralSettings] = None,
        render_language: Language = DEFAULT_LANGUAGE,
    ):
        self.period_from = period_from
        self.period_to = period_to
        self.importer_name = importer_name  # Store importer_name
        self.identifier_map = identifier_map
        self.enable_filtering = enable_filtering
        self.override_org_nr = override_org_nr
        self.config_settings = config_settings
        self.render_language = render_language
        self.modified_fields: List[str] = []

        # Log if an identifier map was provided
        if self.identifier_map is not None:  # Check if it's not None, could be an empty dict
            logger.info(
                f"Initialized with an identifier map containing {len(self.identifier_map)} entries."
            )
        else:
            logger.info("Initialized without an identifier map. Enrichment will be skipped.")

        # Log if configuration was provided
        if self.config_settings:
            logger.info("Initialized with configuration settings.")
        else:
            logger.info("Initialized without configuration settings.")

    def _check_negative_balances(self, security: Security, pos_id: str) -> None:
        """Surface negative non-mutation balances on a security.

        The post-processing layer is unopinionated and lets short positions
        flow through; this is the single place where we sanity-check them.
        We log a warning (with a pointer to the relevant tracking issue
        based on the eCH security category) and then raise so processing
        stops on data that the downstream calculators can't meaningfully
        handle.
        """
        negative_balances = [
            s
            for s in (security.stock or [])
            if not s.mutation and s.quantity is not None and s.quantity < 0
        ]
        if not negative_balances:
            return

        if security.securityCategory == "OPTION":
            issue_ref = "https://github.com/vroonhof/opensteuerauszug/issues/261"
        else:
            issue_ref = "https://github.com/vroonhof/opensteuerauszug/issues/309"
        message = (
            f"Negative balance(s) for security '{pos_id}' "
            f"(category {security.securityCategory}): "
            + ", ".join(f"{s.quantity} on {s.referenceDate}" for s in negative_balances)
            + ". Please double-check the data; "
            f"if you are intentionally holding a short position, see {issue_ref}."
        )
        logger.warning("  Security %s: %s", pos_id, message)
        raise ValueError(message)

    def _generate_tax_statement_id(self, statement: TaxStatement) -> str:
        """
        Generates a new ID for the tax statement based on its content.
        Format per eCH-0196 v2.1 (31 chars): CCCCCCCCCCCCCCCCCCCCCCCYYYYMMDDSS
        CC: Country Code (2 chars, always CH)
        CCCCC: Clearing Number (5 digits, numeric, with leading zeros)
        CCCCCCCCCCCCCC: Customer ID (14 chars, alphanumeric, padded with X)
        YYYYMMDD: Statement Period To Date (8 chars)
        SS: Sequential Number (2 digits, fixed "01")
        """
        # 1. Country Code (2 chars)
        country_code = statement.country
        if (
            not country_code or not country_code.strip()
        ):  # Check for None or empty/whitespace string
            country_code = "XX"
            logger.warning("TaxStatement.country is None, using 'XX' for ID generation.")
        else:
            country_code = country_code.strip()
        country_code = country_code.upper()
        country_code = country_code[:2]  # Ensure 2 chars

        # 2. Clearing Number (5 digits, numeric)
        # Use the existing compute_org_nr function which generates fake clearing numbers
        clearing_number = compute_org_nr(statement, override_org_nr=self.override_org_nr)
        # clearing_number is already a 5-digit string

        # 3. Customer ID (14 chars, alphanumeric): prefix normalized importer name then account id
        customer_id_raw = ""
        customer_id_source = "None"
        if statement.client:  # Check if the list is not empty
            first_client = statement.client[0]
            # Check if clientNumber exists and is not just whitespace
            if first_client.clientNumber and first_client.clientNumber.strip():
                customer_id_raw = first_client.clientNumber.strip()
                customer_id_source = "clientNumber"
            # Else, check if tin exists and is not just whitespace
            elif first_client.tin and first_client.tin.strip():
                customer_id_raw = first_client.tin.strip()
                customer_id_source = "tin"
            else:
                customer_id_raw = "NOIDENTIFIER"  # Placeholder before padding
                customer_id_source = "placeholder_no_client_id"
                logger.warning(
                    "No clientNumber or TIN found for the first client. Using placeholder for customer ID part."
                )
        else:
            customer_id_raw = "NOCLIENTDATA"  # Placeholder before padding
            customer_id_source = "placeholder_no_clients"
            logger.warning(
                "statement.client list is empty. Using placeholder for customer ID part."
            )

        # Normalize importer name (uppercase alphanumeric) and customer/account id (alphanumeric)
        importer_prefix = re.sub(r'[^a-zA-Z0-9]', '', (self.importer_name or '').upper())
        account_id_norm = re.sub(r'[^a-zA-Z0-9]', '', customer_id_raw)

        combined_customer = f"{importer_prefix}{account_id_norm}"
        # Format to exactly 14 characters: truncate or pad with 'X'
        if len(combined_customer) > 14:
            customer_id = combined_customer[:14]
        else:
            customer_id = combined_customer.ljust(14, 'X')

        # 4. Date (8 chars)
        # statement.periodTo is mandatory, so direct access should be safe.
        assert statement.periodTo is not None
        date_str = statement.periodTo.strftime("%Y%m%d")

        # 5. Sequential Number (2 chars)
        seq_no = "01"

        # Concatenate all parts
        final_id = f"{country_code}{clearing_number}{customer_id}{date_str}{seq_no}"

        logger.debug(
            f"Generated ID components: Country='{country_code}', Clearing='{clearing_number}', "
            f"ImporterPrefix='{importer_prefix}', CustRaw='{customer_id_raw}' (Source: {customer_id_source}), "
            f"CustCombined='{customer_id}', Date='{date_str}', Seq='{seq_no}'"
        )

        return final_id

    def calculate(self, statement: TaxStatement) -> TaxStatement:
        self.modified_fields = []
        logger.info("Starting cleanup calculation...")

        # set some standard values
        statement.minorVersion = 22
        statement.periodFrom = self.period_from
        statement.periodTo = self.period_to
        # Defensive for simpler testing in isolation
        statement.taxPeriod = self.period_to.year if self.period_to else None
        statement.country = "CH"  # We are handling Swiss taxes

        # if set assume the importer used the stastment time.
        if not statement.creationDate:
            statement.creationDate = datetime.now()

        # Set canton from configuration (config takes precedence over importer data)
        if self.config_settings and self.config_settings.canton:
            canton_value = self.config_settings.canton
            # Validate canton against allowed values
            valid_cantons = get_args(CantonAbbreviation)
            if canton_value in valid_cantons:
                statement.canton = cast(CantonAbbreviation, canton_value)
                self.modified_fields.append("TaxStatement.canton (from config)")
                logger.info(f"Set canton from configuration: {statement.canton}")
            else:
                logger.warning(
                    f"Invalid canton '{canton_value}'. Valid cantons are: {', '.join(valid_cantons)}"
                )

        # Validate that canton is set by either config or importer
        if not statement.canton:
            error_msg = (
                "Canton is not set. Please either:\n"
                "  1. Set 'canton' in your config.toml [general] section, or\n"
                "  2. Ensure your importer data includes canton information (e.g., IBKR flex report with stateResidentialAddress)"
            )
            logger.error(error_msg)
            raise ValueError(error_msg)

        # Set client name(s) from configuration if client exists but lacks name.
        # Support joint accounts formatted as "First1 Last1 & First2 Last2" by
        # emitting separate <client> elements (eCH-0196 enforces maxLength=30 on
        # firstName and lastName).
        if self.config_settings and self.config_settings.full_name:
            config_full_name = self.config_settings.full_name
            raw_names = [n.strip() for n in config_full_name.split(" & ") if n.strip()]

            def _split_person_name(name_str: str) -> tuple[Optional[str], Optional[str]]:
                parts = name_str.strip().split()
                if len(parts) >= 2:
                    return parts[0], " ".join(parts[1:])
                if len(parts) == 1:
                    return parts[0], None
                return None, None

            parsed_names = [_split_person_name(n) for n in raw_names] or [(None, None)]
            config_first_name, config_last_name = parsed_names[0]

            # If no clients exist, create them with the configured name(s)
            if not statement.client:
                statement.client = [
                    Client(
                        clientNumber=ClientNumber("NOIDENTI"),
                        firstName=fn,
                        lastName=ln,
                    )
                    for fn, ln in parsed_names
                ]
                self.modified_fields.append("TaxStatement.client (created from config)")
                logger.warning(
                    "No clientNumber available from importer; using placeholder 'NOIDENTI'. "
                    "Set a real client number via importer-specific settings."
                )
                logger.info(f"Created client(s) from configuration: {config_full_name}")
            else:
                # If a single unnamed client came from the importer and config defines
                # multiple joint holders ("A & B"), expand to one <client> per holder.
                if (
                    len(statement.client) == 1
                    and len(parsed_names) > 1
                    and not statement.client[0].firstName
                    and not statement.client[0].lastName
                ):
                    base_num = statement.client[0].clientNumber or ClientNumber("NOIDENTI")
                    statement.client = [
                        Client(clientNumber=base_num, firstName=fn, lastName=ln)
                        for fn, ln in parsed_names
                    ]
                    self.modified_fields.append("TaxStatement.client (joint names from config)")
                    logger.info(
                        f"Expanded joint client from configuration into {len(statement.client)} clients: {config_full_name}"
                    )
                else:
                    # Check if existing clients need name updates
                    for i, client in enumerate(statement.client):
                        client_modified = False

                        # Set firstName if not already set
                        if not client.firstName and config_first_name:
                            client.firstName = config_first_name
                            client_modified = True

                        # Set lastName if not already set
                        if not client.lastName and config_last_name:
                            client.lastName = config_last_name
                            client_modified = True

                        # clientNumber is required by the XSD schema; set a placeholder if missing
                        if not client.clientNumber:
                            client.clientNumber = ClientNumber("NOIDENTI")
                            client_modified = True
                            logger.warning(
                                f"Client[{i}] has no clientNumber from importer; using placeholder 'NOIDENTI'. "
                                "Set a real client number via importer-specific settings."
                            )

                        if client_modified:
                            self.modified_fields.append(
                                f"TaxStatement.client[{i}] (name from config)"
                            )
                            logger.info(
                                f"Updated client[{i}] name from configuration: {config_full_name}"
                            )

        # Generate statement ID if it's missing
        if statement.id is None:
            try:
                statement.id = self._generate_tax_statement_id(statement)
                logger.info(f"Generated new TaxStatement.id: {statement.id}")
                self.modified_fields.append("TaxStatement.id (generated)")
            except NotImplementedError as e:  # Should ideally not be raised if logic is complete
                logger.error(f"Error generating TaxStatement.id (NotImplemented): {e}")
            # except Exception as e: # Catch any other unexpected error during ID generation
            #    logger.error(f"Unexpected error during TaxStatement.id generation: {e}")
            #    # statement.id will remain None, allowing process to potentially continue

        # Process Bank Accounts
        liabilities_to_add: List[LiabilityAccount] = []

        if statement.listOfBankAccounts and statement.listOfBankAccounts.bankAccount:
            for idx, bank_account in enumerate(statement.listOfBankAccounts.bankAccount):
                account_id = (
                    bank_account.bankAccountNumber or bank_account.iban or f"BankAccount_{idx+1}"
                )

                # Clear openingDate if it falls outside the reporting window
                if bank_account.openingDate is not None:
                    if not (self.period_from <= bank_account.openingDate <= self.period_to):
                        logger.debug(
                            "  BankAccount %s: Clearing openingDate %s (outside period %s - %s).",
                            account_id,
                            bank_account.openingDate,
                            self.period_from,
                            self.period_to,
                        )
                        bank_account.openingDate = None
                        self.modified_fields.append(f"{account_id}.openingDate (cleared)")

                # Clear closingDate if it falls outside the reporting window
                if bank_account.closingDate is not None:
                    if not (self.period_from <= bank_account.closingDate <= self.period_to):
                        logger.debug(
                            "  BankAccount %s: Clearing closingDate %s (outside period %s - %s).",
                            account_id,
                            bank_account.closingDate,
                            self.period_from,
                            self.period_to,
                        )
                        bank_account.closingDate = None
                        self.modified_fields.append(f"{account_id}.closingDate (cleared)")

                # Handle negative bank account balance
                if bank_account.taxValue and bank_account.taxValue.balance is not None:
                    if bank_account.taxValue.balance < 0:
                        negative_balance = abs(bank_account.taxValue.balance)
                        negative_value = (
                            abs(bank_account.taxValue.value)
                            if bank_account.taxValue.value is not None
                            else negative_balance
                        )

                        logger.info(
                            f"  BankAccount {account_id}: Found negative balance {bank_account.taxValue.balance}. "
                            f"Creating liability account and setting balance to 0."
                        )

                        liability_name = str(bank_account.bankAccountName) or account_id

                        # Create liability account from the negative bank account
                        liability_account = LiabilityAccount(
                            iban=bank_account.iban,
                            bankAccountNumber=bank_account.bankAccountNumber,
                            bankAccountName=BankAccountName(liability_name),
                            bankAccountCountry=bank_account.bankAccountCountry or "CH",
                            bankAccountCurrency=bank_account.bankAccountCurrency or "CHF",
                            openingDate=bank_account.openingDate,
                            closingDate=bank_account.closingDate,
                            totalTaxValue=negative_value,
                            totalGrossRevenueB=Decimal("0"),
                            taxValue=LiabilityAccountTaxValue(
                                referenceDate=bank_account.taxValue.referenceDate,
                                name=bank_account.taxValue.name,
                                balanceCurrency=bank_account.taxValue.balanceCurrency,
                                balance=negative_balance,
                                exchangeRate=bank_account.taxValue.exchangeRate,
                                value=negative_value,
                            ),
                        )
                        liabilities_to_add.append(liability_account)
                        self.modified_fields.append(
                            f"{account_id}.taxValue (converted to liability)"
                        )

                        # Set bank account balance to 0
                        bank_account.taxValue.balance = Decimal("0")
                        bank_account.taxValue.value = Decimal("0")
                        self.modified_fields.append(f"{account_id}.taxValue.balance (set to 0)")

                # Clear taxValue entirely when balance is zero (covers both pre-existing
                # zero balances and those just zeroed out by the negative-balance conversion)
                if bank_account.taxValue and bank_account.taxValue.balance == Decimal("0"):
                    bank_account.taxValue = None
                    self.modified_fields.append(f"{account_id}.taxValue (cleared, zero balance)")

                if bank_account.payment:
                    original_payment_count = len(bank_account.payment)

                    # Sort payments (silently)
                    bank_account.payment = sort_payments(bank_account.payment)

                    if self.enable_filtering:
                        if self.period_from and self.period_to:
                            filtered_payments = [
                                p
                                for p in bank_account.payment
                                if self.period_from <= p.paymentDate <= self.period_to
                            ]
                            removed_count = len(bank_account.payment) - len(filtered_payments)
                            if removed_count > 0:
                                bank_account.payment = filtered_payments
                                self.modified_fields.append(f"{account_id}.payment (filtered)")
                                logger.debug(
                                    f"  BankAccount {account_id}: Filtered {original_payment_count} payments to {len(bank_account.payment)} for period [{self.period_from} - {self.period_to}]."
                                )
                            # No log if no payments were removed by filtering
                        else:
                            logger.info(
                                f"  BankAccount {account_id}: Payment filtering skipped (tax period not fully defined)."
                            )
                    # No log if filtering is disabled globally

                    # Move negative payments to liabilities. The amount is
                    # captured alongside the payment so type-checkers can see
                    # it has been narrowed to non-None.
                    negative_payments = [
                        (p, p.amount)
                        for p in bank_account.payment
                        if p.amount is not None and p.amount < 0
                    ]
                    if negative_payments:
                        # Create liability account payments from negative bank account payments
                        liability_payments = [
                            LiabilityAccountPayment(
                                paymentDate=p.paymentDate,
                                name=p.name,
                                amountCurrency=p.amountCurrency,
                                amount=abs(amount),  # Store as positive
                            )
                            for p, amount in negative_payments
                        ]

                        # Find or create liability account for this currency
                        currency = bank_account.bankAccountCurrency or "CHF"

                        # Check if liability account already exists for this currency
                        existing_liability = None
                        if (
                            statement.listOfLiabilities
                            and statement.listOfLiabilities.liabilityAccount
                        ):
                            for liability in statement.listOfLiabilities.liabilityAccount:
                                if (
                                    liability.bankAccountNumber == bank_account.bankAccountNumber
                                    and liability.bankAccountCurrency == currency
                                ):
                                    existing_liability = liability
                                    break

                        # Also check in liabilities_to_add (from negative balances processed earlier)
                        if not existing_liability:
                            for liability in liabilities_to_add:
                                if (
                                    liability.bankAccountNumber == bank_account.bankAccountNumber
                                    and liability.bankAccountCurrency == currency
                                ):
                                    existing_liability = liability
                                    break

                        if existing_liability:
                            # Append to existing liability account. payment and
                            # totalGrossRevenueB are required (non-Optional) on
                            # the LiabilityAccount model — no None guard needed.
                            existing_liability.payment.extend(liability_payments)
                            existing_liability.totalGrossRevenueB += sum(
                                abs(p.amount) for p in liability_payments if p.amount
                            )
                            logger.info(
                                f"  BankAccount {account_id}: Moved {len(negative_payments)} negative payments to existing liability account."
                            )
                        else:
                            # Create new liability account
                            list_of_liabilities = statement.listOfLiabilities or ListOfLiabilities()
                            statement.listOfLiabilities = list_of_liabilities

                            liability_account = LiabilityAccount(
                                iban=bank_account.iban,
                                bankAccountNumber=bank_account.bankAccountNumber,
                                bankAccountName=bank_account.bankAccountName
                                or BankAccountName(account_id),
                                bankAccountCountry=bank_account.bankAccountCountry or "CH",
                                bankAccountCurrency=currency,
                                openingDate=bank_account.openingDate,
                                closingDate=bank_account.closingDate,
                                payment=liability_payments,
                                totalTaxValue=Decimal("0"),
                                totalGrossRevenueB=sum(
                                    (abs(p.amount) for p in liability_payments if p.amount),
                                    Decimal("0"),
                                ),
                                taxValue=LiabilityAccountTaxValue(
                                    referenceDate=self.period_to,
                                    name=get_text("debit_interest", self.render_language),
                                    balanceCurrency=currency,
                                    balance=Decimal("0"),
                                    value=Decimal("0"),
                                ),
                            )
                            list_of_liabilities.liabilityAccount.append(liability_account)
                            logger.info(
                                f"  BankAccount {account_id}: Created new liability account for {len(negative_payments)} negative payments."
                            )

                        # Remove negative payments from bank account
                        bank_account.payment = [
                            p for p in bank_account.payment if p.amount is None or p.amount >= 0
                        ]
                        self.modified_fields.append(
                            f"{account_id}.payment (moved negative to liabilities)"
                        )

        else:
            logger.info("No bank accounts found to process.")

        # Add any liabilities created from negative bank account balances
        if liabilities_to_add:
            if statement.listOfLiabilities is None:
                logger.info(
                    f"Created listOfLiabilities to hold {len(liabilities_to_add)} liability account(s) from negative bank balances."
                )
            list_of_liabilities = statement.listOfLiabilities or ListOfLiabilities()
            statement.listOfLiabilities = list_of_liabilities

            # Add the new liabilities
            list_of_liabilities.liabilityAccount.extend(liabilities_to_add)
            logger.info(
                f"Added {len(liabilities_to_add)} liability account(s) from negative bank account balances."
            )
            self.modified_fields.append(
                f"listOfLiabilities (added {len(liabilities_to_add)} accounts from negative balances)"
            )

        # Clear zero-balance taxValues on existing liability accounts
        if statement.listOfLiabilities and statement.listOfLiabilities.liabilityAccount:
            for liability in statement.listOfLiabilities.liabilityAccount:
                if liability.taxValue and liability.taxValue.balance == Decimal("0"):
                    liability_id = str(
                        liability.iban
                        or liability.bankAccountNumber
                        or liability.bankAccountName
                        or "?"
                    )
                    liability.taxValue = None
                    self.modified_fields.append(
                        f"liability {liability_id}.taxValue (cleared, zero balance)"
                    )

        # Process Securities Accounts
        if statement.listOfSecurities and statement.listOfSecurities.depot:
            for depot_idx, depot in enumerate(statement.listOfSecurities.depot):
                depot_id = depot.depotNumber or f"Depot_{depot_idx+1}"
                if depot.security:
                    pruned_candidates: set[int] = set()
                    for sec_idx, security in enumerate(depot.security):
                        security_id_parts = [
                            security.isin,
                            str(security.valorNumber) if security.valorNumber else None,
                            security.securityName,
                        ]
                        security_display_id = next(
                            (s_id for s_id in security_id_parts if s_id), f"Security_{sec_idx+1}"
                        )
                        pos_id = f"{depot_id}/{security_display_id}"  # Original pos_id for logging before enrichment

                        # Identifier Enrichment Logic
                        if self.identifier_map:
                            if security.symbol:
                                lookup_key = security.symbol
                            elif security.securityName:
                                lookup_key = security.securityName
                            else:
                                continue

                            if (
                                not security.isin
                                or not security.valorNumber
                                or security.valorNumber == 0
                            ) and lookup_key in self.identifier_map:
                                found_identifiers = self.identifier_map[lookup_key]
                                enriched = False
                                if not security.isin and found_identifiers.get('isin'):
                                    security.isin = found_identifiers['isin']
                                    enriched = True

                                if (
                                    not security.valorNumber or security.valorNumber == 0
                                ) and found_identifiers.get('valor'):
                                    # Valor in map is already int or None due to loading logic
                                    security.valorNumber = found_identifiers['valor']
                                    enriched = True

                                if enriched:
                                    # Update security_display_id and pos_id for subsequent logging if identifiers changed
                                    new_security_id_parts = [
                                        security.isin,
                                        str(security.valorNumber) if security.valorNumber else None,
                                        security.securityName,
                                    ]
                                    security_display_id = next(
                                        (s_id for s_id in new_security_id_parts if s_id),
                                        f"Security_{sec_idx+1}",
                                    )
                                    # Reconstruct pos_id based on potentially new security_display_id
                                    # This ensures logs for filtering etc. use the enriched ID.
                                    # However, for the enrichment log itself, we use the original pos_id or lookup_symbol.
                                    log_pos_id_for_enrichment = f"{depot_id}/{lookup_key}"  # Use symbol for this specific log.
                                    logger.info(
                                        f"  Security {log_pos_id_for_enrichment}: Enriched ISIN/Valor from identifier file using symbol '{lookup_key}'."
                                    )
                                    self.modified_fields.append(
                                        f"{log_pos_id_for_enrichment} (enriched)"
                                    )
                                    # Update pos_id for subsequent operations in this loop, if needed
                                    pos_id = f"{depot_id}/{security_display_id}"

                        full_stock_history: List[SecurityStock] = []
                        if security.stock:
                            original_stock_count = len(security.stock)

                            # Sort stock events (silently)
                            security.stock = sort_security_stocks(security.stock)

                            # Keep the full, sorted stock history for quantity reconciliation
                            # even if we filter security.stock for the final XML representation.
                            full_stock_history = list(security.stock)

                            self._check_negative_balances(security, pos_id)

                            # End of period balances are reflected in the tax value
                            if self.period_to:
                                period_end_plus_one = self.period_to + timedelta(days=1)
                                find_index = find_index_of_date(period_end_plus_one, security.stock)
                                if find_index < len(security.stock):
                                    candidate = security.stock[find_index]
                                    if (
                                        candidate.referenceDate == period_end_plus_one
                                        and not candidate.mutation
                                    ):
                                        # First balance after the period end is the end balance of the period.
                                        # Omit taxValue for zero closing balances; also clear any pre-existing one.
                                        if (
                                            candidate.quantity is not None
                                            and candidate.quantity != Decimal('0')
                                        ):
                                            security.taxValue = SecurityTaxValue(
                                                referenceDate=self.period_to,
                                                quotationType=candidate.quotationType,
                                                quantity=candidate.quantity,
                                                balanceCurrency=candidate.balanceCurrency,
                                                balance=candidate.balance,
                                                unitPrice=candidate.unitPrice,
                                            )
                                        else:
                                            security.taxValue = None

                            # TODO Should we ensure the balances at the start and end of the period are
                            #       present here instead of in the importers?.
                            if self.enable_filtering:
                                # could have used bisect
                                if self.period_from and self.period_to:
                                    newly_filtered_stocks = []
                                    seen_opening_balances = set()
                                    for s_event in security.stock:
                                        keep_event = False
                                        if s_event.mutation:  # It's a transaction/mutation
                                            # Keep mutations if they fall within the tax period
                                            if (
                                                self.period_from
                                                <= s_event.referenceDate
                                                <= self.period_to
                                            ):
                                                keep_event = True
                                        else:  # It's a balance (not a mutation)
                                            # Keep balances only if they are at the start of the period
                                            if s_event.referenceDate == self.period_from:
                                                bal_key = (
                                                    s_event.referenceDate,
                                                    s_event.quantity,
                                                    s_event.balanceCurrency,
                                                )
                                                if bal_key not in seen_opening_balances:
                                                    seen_opening_balances.add(bal_key)
                                                    keep_event = True

                                        if keep_event:
                                            newly_filtered_stocks.append(s_event)

                                    removed_count = len(security.stock) - len(newly_filtered_stocks)
                                    if removed_count > 0:
                                        security.stock = newly_filtered_stocks
                                        self.modified_fields.append(f"{pos_id}.stock (filtered)")
                                        logger.debug(
                                            f"  Security {pos_id}: Filtered {original_stock_count} stock events to {len(security.stock)} for period [{self.period_from} - {self.period_to}] (retaining start/end balances & period mutations)."
                                        )
                                    # No log if no stock events were removed by filtering
                                else:
                                    logger.info(
                                        f"  Security {pos_id}: Stock event filtering skipped (tax period not fully defined)."
                                    )
                            # No log if filtering is disabled globally

                        original_sec_payment_count = (
                            len(security.payment) if security.payment else 0
                        )
                        # Process Security Payments for the current security
                        if security.payment:
                            # Sort security payments (silently)
                            security.payment = sort_security_payments(security.payment)

                            if self.enable_filtering:
                                if self.period_from and self.period_to:
                                    filtered_sec_payments = [
                                        p
                                        for p in security.payment
                                        if self.period_from <= p.paymentDate <= self.period_to
                                    ]
                                    removed_sec_payment_count = len(security.payment) - len(
                                        filtered_sec_payments
                                    )
                                    if removed_sec_payment_count > 0:
                                        security.payment = filtered_sec_payments
                                        self.modified_fields.append(f"{pos_id}.payment (filtered)")
                                        logger.debug(
                                            f"  Security {pos_id}: Filtered {original_sec_payment_count} security payments to {len(security.payment)} for period [{self.period_from} - {self.period_to}]."
                                        )
                                else:
                                    logger.info(
                                        f"  Security {pos_id}: Security payment filtering skipped (tax period not fully defined)."
                                    )

                            payments_needing_qty_update = any(
                                p.quantity is None for p in security.payment
                            )

                            if payments_needing_qty_update and not full_stock_history:
                                # security_display_id and depot_id are defined above
                                raise ValueError(
                                    f"Missing stock data (Security.stock is None or empty) for security '{security_display_id}' "
                                    f"(Depot: {depot_id}, ISIN: {security.isin or 'N/A'}, Valor: {security.valorNumber or 'N/A'}) "
                                    f"which has payments requiring quantity calculation. Cannot proceed."
                                )

                            # --- Calculate SecurityPayment.quantity where it is missing (None) ---
                            # This block is now only entered if full_stock_history is guaranteed to be non-empty (due to the check above)
                            # OR if no payments needed update in the first place.
                            if payments_needing_qty_update and full_stock_history:
                                reconciler = PositionReconciler(
                                    full_stock_history, identifier=f"{pos_id}-payment-qty-reconcile"
                                )
                                for payment_event in security.payment:
                                    if payment_event.quantity is None:
                                        date_to_use_for_reconciliation = payment_event.paymentDate
                                        log_date_source = "paymentDate"
                                        if payment_event.exDate:
                                            date_to_use_for_reconciliation = payment_event.exDate
                                            log_date_source = "exDate"
                                            # Removed the preliminary "Using exDate..." log as requested.
                                            # The information will be in the success or error message.
                                        reconciled_quantity_info = (
                                            reconciler.synthesize_position_at_date(
                                                date_to_use_for_reconciliation,
                                                assume_zero_if_no_balances=True,
                                            )
                                        )

                                        if (
                                            reconciled_quantity_info is not None
                                            and reconciled_quantity_info.quantity is not None
                                        ):
                                            original_dummy_qty = payment_event.quantity
                                            payment_event.quantity = (
                                                reconciled_quantity_info.quantity
                                            )
                                            payment_identifier_log = f"Payment (Name: {payment_event.name or 'N/A'}, Date: {payment_event.paymentDate}, exDate: {payment_event.exDate or 'N/A'})"
                                            self.modified_fields.append(
                                                f"{pos_id}.{payment_identifier_log}.quantity (updated via {log_date_source})"
                                            )
                                            logger.debug(
                                                f"  Security {pos_id}: Updated quantity for {payment_identifier_log} to {payment_event.quantity} "
                                                f"using {log_date_source} ({date_to_use_for_reconciliation}). Original dummy: {original_dummy_qty}."
                                            )
                                        else:
                                            # Construct security_display_id for error message using the already available 'pos_id'
                                            # which is f"{depot_id}/{security_display_id}"
                                            # security_display_id itself is defined at the start of the security loop.
                                            error_message = (
                                                f"Could not determine stock quantity for security '{security_display_id}' "
                                                f"(Depot: {depot_id}, Payment: '{payment_event.name or 'N/A'}' on {payment_event.paymentDate}, exDate: {payment_event.exDate or 'N/A'}) "
                                                f"using date {date_to_use_for_reconciliation} (as {log_date_source}). Check stock history. Current quantity remains {payment_event.quantity}."
                                            )
                                            raise ValueError(error_message)
                            # The case of (security.payment and not security.stock and payments_needing_qty_update)
                            # is now handled by the ValueError raised before this loop.
                            # If payments_needing_qty_update is False, this loop isn't problematic even if security.stock is empty.
                            # --- End Calculate SecurityPayment.quantity ---

                        if (
                            self.enable_filtering
                            and self.period_from
                            and self.period_to
                            and (bool(full_stock_history) or original_sec_payment_count > 0)
                            and security.taxValue is None
                            and not security.stock
                            and not security.payment
                        ):
                            pruned_candidates.add(sec_idx)
                        elif security.symbol and (
                            not security.isin
                            and (not security.valorNumber or security.valorNumber == 0)
                        ):
                            # Warn about kept securities that still lack an ISIN and valor number.
                            # Emitting here avoids spurious warnings for pruned out-of-period
                            # securities and prevents stripping warnings for the same symbol kept
                            # in another depot.
                            warning_msg = (
                                f"Symbol '{security.symbol}' could not be mapped "
                                "to an ISIN or Valor number. Add it to the "
                                "security_identifiers.csv file to fix this."
                            )
                            logger.warning("  Security %s: %s", pos_id, warning_msg)
                            statement.critical_warnings.append(
                                CriticalWarning(
                                    category=CriticalWarningCategory.UNMAPPED_SYMBOL,
                                    message=warning_msg,
                                    source="CleanupCalculator",
                                    identifier=security.symbol,
                                )
                            )

                    # Prune securities whose entire stock/payment history fell outside
                    # the filtered tax period (e.g. first purchased after period_to).
                    if pruned_candidates:
                        kept_securities = []
                        for sec_idx, security in enumerate(depot.security):
                            if sec_idx in pruned_candidates:
                                self.modified_fields.append(
                                    f"{depot_id}/{security.symbol or security.securityName} (pruned empty)"
                                )
                                logger.debug(
                                    f"  Depot {depot_id}: Pruned zero-activity security '{security.securityName}' outside period [{self.period_from} - {self.period_to}]."
                                )
                            else:
                                kept_securities.append(security)
                        depot.security = kept_securities
        else:
            logger.info("No securities accounts found to process.")

        if self.modified_fields:
            logger.info(
                f"Cleanup calculation finished. Summary: Modified fields count: {len(self.modified_fields)}"
            )
            logger.debug(f"Detailed list of modified fields: {', '.join(self.modified_fields)}")
        else:
            logger.info("Cleanup calculation finished. No data was modified.")  # Adjusted log
        return statement
