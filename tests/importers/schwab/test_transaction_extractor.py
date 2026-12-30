import pytest
from datetime import date
from decimal import Decimal
from typing import List, Optional, Tuple

from opensteuerauszug.importers.schwab.transaction_extractor import TransactionExtractor
from opensteuerauszug.model.position import Position, SecurityPosition, CashPosition
from opensteuerauszug.model.ech0196 import SecurityStock, SecurityPayment


# Helper to create a TransactionExtractor instance with a dummy filename
def create_extractor(
    filename_for_depot_test: str = "Individual_XXX123_Transactions_20240101-000000.json",
) -> TransactionExtractor:
    return TransactionExtractor(filename_for_depot_test, render_language='en')


# Helper to run extraction and perform common checks
def run_extraction_test(
    extractor: TransactionExtractor, data: dict, expected_count: int
) -> Optional[
    List[
        Tuple[
            Position, List[SecurityStock], Optional[List[SecurityPayment]], str, Tuple[date, date]
        ]
    ]
]:
    result = extractor._extract_transactions_from_dict(data)
    if expected_count == 0:
        assert result is None or len(result) == 0
        return result

    assert result is not None
    assert len(result) == expected_count
    return result


# Helper function to find a specific position type in the results
def find_position(
    results: List[
        Tuple[
            Position, List[SecurityStock], Optional[List[SecurityPayment]], str, Tuple[date, date]
        ]
    ],
    position_type: type,
    symbol: Optional[str] = None,
) -> Optional[Tuple[Position, List[SecurityStock], Optional[List[SecurityPayment]]]]:
    for pos, stocks, payments, _, _ in results:
        # Check specifically for CashPosition first if that's the target type
        if position_type == CashPosition and isinstance(pos, CashPosition):
            return (pos, stocks, payments)
        # Check for SecurityPosition if that's the target type
        elif position_type == SecurityPosition and isinstance(pos, SecurityPosition):
            # If looking for a specific symbol, check it
            if symbol is not None:
                if pos.symbol == symbol:
                    return (pos, stocks, payments)
            else:  # If no specific symbol requested, return the first SecurityPosition found
                return (pos, stocks, payments)
    return None


class TestSchwabTransactionExtractor:

    def test_empty_data(self):
        extractor = create_extractor()
        assert extractor._extract_transactions_from_dict({}) is None

    def test_missing_dates(self):
        extractor = create_extractor()
        data = {"BrokerageTransactions": []}  # Missing FromDate, ToDate
        assert extractor._extract_transactions_from_dict(data) is None

    def test_invalid_date_format(self):
        extractor = create_extractor()
        data = {"FromDate": "01-01-2024", "ToDate": "12/31/2024", "BrokerageTransactions": []}
        assert extractor._extract_transactions_from_dict(data) is None
        data = {"FromDate": "01/01/2024", "ToDate": "31/12/2024", "BrokerageTransactions": []}
        assert extractor._extract_transactions_from_dict(data) is None

    def test_date_range_extraction(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "06/15/2024",
                    "Action": "Credit Interest",
                    "Amount": "$1.23",
                    "Description": "Interest",
                }
            ],
        }
        expected_start_date = date(2024, 1, 1)
        expected_end_date = date(2024, 12, 31)

        processed_result = run_extraction_test(extractor, data, 1)
        assert processed_result is not None
        assert len(processed_result) == 1
        pos, stocks, payments, depot, date_range = processed_result[0]
        assert date_range == (expected_start_date, expected_end_date)
        assert isinstance(pos, CashPosition)
        assert stocks is not None and len(stocks) == 1
        assert payments is not None and len(payments) == 1

    def test_depot_brokerage_extraction_normal(self):
        extractor = create_extractor(
            filename_for_depot_test="Individual_XXX123_Transactions_20240101.json"
        )
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {"Date": "01/10/2024", "Action": "Credit Interest", "Amount": "10.00"}
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        pos, stocks, payments, depot, _ = result[0]
        assert isinstance(pos, CashPosition)
        assert depot == "123"

    def test_depot_brokerage_extraction_short_numeric(self):
        extractor = create_extractor(
            filename_for_depot_test="Account_Y99_Transactions_20240101.json"
        )
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {"Date": "01/10/2024", "Action": "Credit Interest", "Amount": "10.00"}
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        assert result[0][3] == "99"  # Uses the full numeric part if less than 3 digits

    def test_depot_brokerage_extraction_alphanumeric_suffix(self):
        extractor = create_extractor(
            filename_for_depot_test="Trust_ABC789_Transactions_20240101.json"
        )
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {"Date": "01/10/2024", "Action": "Credit Interest", "Amount": "10.00"}
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        assert result[0][3] == "789"

    def test_depot_brokerage_extraction_no_digits_fallback(self):
        # Test fallback when no digits are in the guessed account part
        extractor = create_extractor(
            filename_for_depot_test="MyCustomAccount_Transactions_20240101.json"
        )
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {"Date": "01/10/2024", "Action": "Credit Interest", "Amount": "10.00"}
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        assert result[0][3] == "MyCustomAccount"

    def test_depot_awards(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "Transactions": [
                {
                    "Date": "03/06/2024",
                    "Action": "Deposit",
                    "Symbol": "GOOG",
                    "Quantity": "25.0",
                    "Description": "RS (Restricted Stock)",
                    "TransactionDetails": [
                        {
                            "Details": {
                                "AwardDate": "01/15/2023",
                                "AwardId": "AWD123",
                                "VestDate": "03/06/2024",
                                "VestFairMarketValue": "$130.50",
                            }
                        }
                    ],
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)  # GOOG only, cash movement implicit
        assert result is not None
        goog_data = find_position(result, SecurityPosition, "GOOG")
        assert goog_data is not None

        pos, stocks, payments = goog_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "GOOG"
        assert pos.depot == "AWARDS"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 3, 6)
        assert stock.mutation is True
        assert stock.quantity == Decimal("25.0")
        assert stock.unitPrice == Decimal("130.50")
        assert stock.balance is None
        assert stock.name is not None
        assert (
            stock.name
            == "Deposit (Award ID: AWD123, Award Date: 01/15/2023, Vest Date: 03/06/2024, FMV: $130.50)"
        )

    def test_action_buy(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "Buy",
                    "Symbol": "MSFT",
                    "Description": "MICROSOFT CORP",
                    "Quantity": "10.5",
                    "Price": "300.00",
                    "Amount": "-$3,150.00",  # This amount might or might not include fees in real data
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # Expect MSFT + Cash
        assert result is not None
        msft_data = find_position(result, SecurityPosition, "MSFT")
        cash_data = find_position(result, CashPosition)
        assert msft_data is not None
        assert cash_data is not None

        pos, stocks, payments = msft_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "MSFT"
        assert pos.depot == "123"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 3, 15)
        assert stock.mutation is True
        assert stock.quotationType == "PIECE"
        assert stock.quantity == Decimal("10.5")
        assert stock.unitPrice == Decimal("300.00")
        assert stock.name is not None
        assert stock.name == "Buy"

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(2024, 3, 15)
        assert cash_stock_entry.mutation is True
        assert cash_stock_entry.quantity == Decimal("-3150.00")
        assert cash_stock_entry.name == "Cash out for Buy MSFT"

    def test_action_sale_negative_qty_raises_exception(self, capsys):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "04/20/2024",
                    "Action": "Sale",
                    "Symbol": "AAPL",
                    "Description": "APPLE INC",
                    "Quantity": "-5",
                    "Price": "170.00",
                    "Amount": "$850.00",
                }
            ],
        }
        with pytest.raises(ValueError) as excinfo:
            run_extraction_test(extractor, data, 0)  # Expect no successful items due to exception
        assert "Invalid negative quantity (-5) for 'Sale' action for symbol AAPL" in str(
            excinfo.value
        )

    def test_action_sale_positive_qty(self):  # If Schwab data sometimes uses positive Qty for sale
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "04/21/2024",
                    "Action": "Sale",
                    "Symbol": "NVDA",
                    "Description": "NVIDIA CORP",
                    "Quantity": "2",
                    "Price": "900.00",
                    "Amount": "$1,800.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # Expect NVDA + Cash
        assert result is not None
        nvda_data = find_position(result, SecurityPosition, "NVDA")
        cash_data = find_position(result, CashPosition)
        assert nvda_data is not None
        assert cash_data is not None

        pos, stocks, payments = nvda_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "NVDA"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.mutation is True
        assert stock.quantity == Decimal("-2")  # Should be converted to negative
        assert stock.unitPrice == Decimal("900.00")
        assert stock.name is not None
        assert stock.name == "Sale"

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(2024, 4, 21)
        assert cash_stock_entry.mutation is True
        assert cash_stock_entry.quantity == Decimal("1800.00")
        assert cash_stock_entry.name == "Cash in for Sale NVDA"

    def test_action_credit_interest(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "06/30/2024",
                    "Action": "Credit Interest",
                    "Description": "SCHWAB BANK INTEREST",
                    "Amount": "$12.34",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None

        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)

        # Check payment
        assert payments is not None
        assert len(payments) == 1
        payment = payments[0]
        assert payment.paymentDate == date(2024, 6, 30)
        assert payment.amount == Decimal("12.34")
        assert payment.grossRevenueB == Decimal("12.34")
        assert payment.name is not None
        assert payment.name == "Credit Interest"

        # Check stock mutation
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 6, 30)
        assert stock.mutation is True
        assert stock.quantity == Decimal("12.34")
        assert stock.balance == Decimal("12.34")
        assert stock.name == "Cash in for Credit Interest"

    def test_action_dividend(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "09/15/2024",
                    "Action": "Dividend",
                    "Symbol": "JNJ",
                    "Description": "JOHNSON & JOHNSON DIVIDEND",
                    "Quantity": "100",  # Shares that received dividend
                    "Amount": "$150.75",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # JNJ SecurityPosition + CashPosition
        assert result is not None
        jnj_data = find_position(result, SecurityPosition, "JNJ")
        cash_data = find_position(result, CashPosition)
        assert jnj_data is not None
        assert cash_data is not None

        pos, stocks, payments = jnj_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "JNJ"
        assert not stocks  # No stock movement on the security itself for a cash dividend
        assert payments is not None
        assert len(payments) == 1  # Only the dividend payment
        payment = payments[0]
        assert payment.paymentDate == date(2024, 9, 15)
        assert payment.grossRevenueB == Decimal("150.75")
        assert payment.name is not None
        assert payment.name == "Dividend"

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None  # CashPosition does not have its own SecurityPayment list
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(2024, 9, 15)
        assert cash_stock_entry.mutation is True
        assert cash_stock_entry.quantity == Decimal("150.75")
        assert cash_stock_entry.balance == Decimal(
            "150.75"
        )  # Assuming balance reflects this transaction
        assert cash_stock_entry.name == f"Cash in for Dividend {pos.symbol}"

    def test_action_reinvest_dividend(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "07/01/2024",
                    "Action": "Reinvest Dividend",
                    "Symbol": "SPY",
                    "Description": "SPDR S&P 500 ETF TRUST DIV REINV",
                    "Quantity": "1.2345",
                    "Price": "450.10",  # Price of shares bought
                    "Amount": "$555.65",  # Total dividend amount reinvested
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # SPY SecurityPosition + net cash
        assert result is not None

        spy_data = find_position(result, SecurityPosition, "SPY")
        cash_data = find_position(result, CashPosition)
        assert spy_data is not None
        assert cash_data is not None

        pos, stocks, payments = spy_data  # SPY SecurityPosition
        assert isinstance(pos, SecurityPosition), f"Expected SecurityPosition, got {type(pos)}"
        assert pos.symbol == "SPY"

        assert (
            payments is not None
        ), "Payments should exist for reinvested dividend on SecurityPosition"
        assert len(payments) == 1, "Expected one payment entry for the dividend itself"
        payment = payments[0]
        assert payment.grossRevenueB == Decimal(
            "555.65"
        ), "Gross revenue B should match total dividend amount"
        assert payment.name is not None
        assert payment.name == "Dividend"  # Name for the dividend payment part

        assert (
            stocks is not None
        ), "Stocks should exist for shares acquired through reinvestment on SecurityPosition"
        assert len(stocks) == 0, "Stock purchase for reinvest should different transaction"

        cash_pos, cash_stocks, cash_payments = cash_data  # CashPosition
        assert isinstance(cash_pos, CashPosition), f"Expected CashPosition, got {type(cash_pos)}"
        assert cash_payments is None, "CashPosition should not have its own SecurityPayment list"
        assert cash_stocks is not None, "Cash stocks should exist for the cash movement"
        assert len(cash_stocks) == 1, "Expected one stock entry for the cash movement"
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(
            2024, 7, 1
        ), "Reference date should match transaction date"
        assert cash_stock_entry.mutation is True, "Cash stock entry should be a mutation"
        assert cash_stock_entry.quantity == Decimal("555.65")

    def test_action_dividend_reinvestment_creates_cash_outflow(self):
        extractor = create_extractor("EquityAwardsCenter_Transactions_20260916082416.json")
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "12/15/2025",
                    "Action": "Dividend Reinvestment",
                    "Symbol": "GOOG",
                    "Description": "Debit",
                    "Amount": "-$558.74",
                },
                {
                    "Date": "12/15/2025",
                    "Action": "Deposit",
                    "Symbol": "GOOG",
                    "Quantity": "1.8079",
                    "Description": "Div Reinv",
                    "TransactionDetails": [{"Details": {"PurchasePrice": "$309.0497"}}],
                },
            ],
        }

        result = run_extraction_test(extractor, data, 2)
        assert result is not None

        goog_data = find_position(result, SecurityPosition, "GOOG")
        cash_data = find_position(result, CashPosition)
        assert goog_data is not None
        assert cash_data is not None

        _, stocks, payments = goog_data
        assert len(stocks) == 1
        assert stocks[0].quantity == Decimal("1.8079")
        assert payments is None

        _, cash_stocks, cash_payments = cash_data
        assert cash_payments is None
        assert len(cash_stocks) == 1
        cash_stock = cash_stocks[0]
        assert cash_stock.quantity == Decimal("-558.74")
        assert cash_stock.balance == Decimal("-558.74")
        assert cash_stock.requires_settlement is True

    def test_action_qual_div_reinvest(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "BrokerageTransactions": [
                {
                    "Date": "02/13/2025",
                    "Action": "Qual Div Reinvest",
                    "Symbol": "AAPL",
                    "Description": "APPLE INC",
                    "Amount": "$10.18",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)
        assert result is not None

        aapl_data = find_position(result, SecurityPosition, "AAPL")
        cash_data = find_position(result, CashPosition)
        assert aapl_data is not None
        assert cash_data is not None

        pos, stocks, payments = aapl_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "AAPL"
        assert stocks is not None
        assert len(stocks) == 0
        assert payments is not None
        assert len(payments) == 1
        payment = payments[0]
        assert payment.name == "Dividend"
        assert payment.grossRevenueB == Decimal("10.18")
        assert payment.amount == Decimal("10.18")

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(2025, 2, 13)
        assert cash_stock_entry.mutation is True
        assert cash_stock_entry.quantity == Decimal("10.18")
        assert cash_stock_entry.name == "Cash in for Dividend AAPL"

    def test_action_stock_split(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "08/01/2024",
                    "Action": "Stock Split",
                    "Symbol": "AMZN",
                    "Description": "AMAZON.COM INC 20 FOR 1 FORWARD STOCK SPLIT",
                    "Quantity": "190",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        pos, stocks, payments, depot, _ = result[0]
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "AMZN"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 8, 1)
        assert stock.mutation is True
        assert stock.quantity == Decimal("190")
        assert stock.unitPrice is None
        assert stock.balance is None
        assert stock.name is not None
        assert stock.name == "Stock Split"

    def test_action_deposit_awards(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "Transactions": [
                {
                    "Date": "03/06/2024",
                    "Action": "Deposit",
                    "Symbol": "GOOGL",
                    "Quantity": "25.0",
                    "Description": "RS (Restricted Stock)",
                    "TransactionDetails": [
                        {
                            "Details": {
                                "AwardDate": "01/15/2023",
                                "AwardId": "AWD123",
                                "VestDate": "03/06/2024",
                                "VestFairMarketValue": "$130.50",
                            }
                        }
                    ],
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)  # GOOGL only
        assert result is not None
        googl_data = find_position(result, SecurityPosition, "GOOGL")
        assert googl_data is not None

        pos, stocks, payments = googl_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "GOOGL"
        assert pos.depot == "AWARDS"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 3, 6)
        assert stock.mutation is True
        assert stock.quantity == Decimal("25.0")
        assert stock.unitPrice == Decimal("130.50")
        assert stock.balance is None
        assert stock.name is not None
        assert (
            stock.name
            == "Deposit (Award ID: AWD123, Award Date: 01/15/2023, Vest Date: 03/06/2024, FMV: $130.50)"
        )

    def test_action_tax_withholding(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "09/15/2024",
                    "Action": "Tax Withholding",
                    "Symbol": "JNJ",
                    "Description": "NONRES TAX WITHHELD",
                    "Amount": "$-22.50",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # JNJ + Cash
        assert result is not None
        jnj_data = find_position(result, SecurityPosition, "JNJ")
        cash_data = find_position(result, CashPosition)
        assert jnj_data is not None
        assert cash_data is not None

        pos, stocks, payments = jnj_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "JNJ"
        assert not stocks
        assert payments is not None
        assert len(payments) == 1  # The tax payment itself
        payment = payments[0]
        assert payment.amount == Decimal("-22.50")
        assert payment.nonRecoverableTax == Decimal("22.50")
        assert payment.grossRevenueB is None
        assert payment.name is not None
        assert payment.name == "Tax Withholding"

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(2024, 9, 15)
        assert cash_stock_entry.quantity == Decimal("-22.50")
        assert cash_stock_entry.balance == Decimal("-22.50")
        assert cash_stock_entry.name == "Cash flow for Tax Withholding JNJ"

    def test_action_nra_tax_adj_positive(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "10/01/2024",
                    "Action": "NRA Tax Adj",
                    "Symbol": "MSFT",
                    "Description": "TAX ADJUSTMENT RECEIVED",
                    "Amount": "$5.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # MSFT + Cash
        assert result is not None
        msft_data = find_position(result, SecurityPosition, "MSFT")
        cash_data = find_position(result, CashPosition)
        assert msft_data is not None
        assert cash_data is not None

        pos, stocks, payments = msft_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "MSFT"
        assert not stocks
        assert payments is not None
        assert len(payments) == 1
        payment = payments[0]
        assert payment.amount == Decimal("5.00")
        # Positive amount = withholding reversal, recorded as negative nonRecoverableTax.
        assert payment.grossRevenueB is None
        assert payment.nonRecoverableTax == Decimal("-5.00")
        assert payment.nonRecoverableTaxAmountOriginal == Decimal("-5.00")
        assert payment.name is not None
        assert payment.name == "NRA Tax Adj"

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(2024, 10, 1)
        assert cash_stock_entry.quantity == Decimal("5.00")
        assert cash_stock_entry.balance == Decimal("5.00")
        assert cash_stock_entry.name == "Cash flow for NRA Tax Adj MSFT"

    def test_action_cash_in_lieu(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "08/01/2024",
                    "Action": "Cash In Lieu",
                    "Symbol": "AMZN",
                    "Description": "CASH IN LIEU OF FRACTIONAL SHARES",
                    "Amount": "$50.25",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)  # Just Cash
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        cash_stock_entry = cash_stocks[0]
        assert cash_stock_entry.referenceDate == date(2024, 8, 1)
        assert cash_stock_entry.quantity == Decimal("50.25")
        assert cash_stock_entry.balance == Decimal("50.25")
        assert cash_stock_entry.name == "Cash in for Cash In Lieu AMZN"

    def test_action_journal_security(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "11/05/2024",
                    "Action": "Journal",
                    "Symbol": "GOOG",
                    "Description": "JOURNALED SHARES IN",
                    "Quantity": "10",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        pos, stocks, payments, depot, _ = result[0]
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "GOOG"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 11, 5)
        assert stock.mutation is True
        assert stock.quantity == Decimal("10")
        assert stock.name is not None
        assert stock.name == "Journal (Shares)"

    def test_action_journaled_shares_security_is_supported(self):
        extractor = create_extractor(
            filename_for_depot_test="Brokerage_XX742_Transactions_20250520.json"
        )
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "BrokerageTransactions": [
                {
                    "Date": "04/30/2025",
                    "Action": "Journaled Shares",
                    "Symbol": "NOVN",
                    "Description": "NOVARTIS AG",
                    "Quantity": "71.322",
                    "Price": "$95.10",
                    "Amount": "",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        novn_data = find_position(result, SecurityPosition, "NOVN")
        assert novn_data is not None

        pos, stocks, payments = novn_data
        assert isinstance(pos, SecurityPosition)
        assert pos.depot == "742"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2025, 4, 30)
        assert stock.mutation is True
        assert stock.quantity == Decimal("71.322")
        assert stock.name == "Journaled Shares (Shares)"
        assert stock.unitPrice is None

    def test_action_journal_cash(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "11/06/2024",
                    "Action": "Journal",
                    "Description": "INTERNAL TRANSFER OF FUNDS",
                    "Amount": "$-500.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        pos, stocks, payments, depot, _ = result[0]
        assert isinstance(pos, CashPosition)

        # For cash journal, we expect a SecurityStock entry reflecting the cash movement
        assert stocks is not None
        assert len(stocks) == 1
        cash_flow_stock = stocks[0]
        assert cash_flow_stock.referenceDate == date(2024, 11, 6)
        assert cash_flow_stock.mutation is True
        assert cash_flow_stock.quantity == Decimal("-500.00")
        assert cash_flow_stock.balance == Decimal(
            "-500.00"
        )  # Assuming balance reflects this single transaction
        assert cash_flow_stock.name == "Cash Journal"
        assert cash_flow_stock.unitPrice is None  # No unit price for cash journal stock entry

        # For this type of cash journal, payments might be None if all info is in SecurityStock
        assert payments is None

    def test_action_wire_transfer_with_security_symbol(self):
        """Wire Transfer associated with a security (equity awards style) creates a cash mutation."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "BrokerageTransactions": [
                {
                    "Date": "08/29/2025",
                    "Action": "Wire Transfer",
                    "Symbol": "GOOG",
                    "Quantity": None,
                    "Description": "Cash Disbursement",
                    "FeesAndCommissions": "",
                    "DisbursementElection": None,
                    "Amount": "-$14,966.35",
                    "TransactionDetails": [],
                }
            ],
        }
        # Expect one cash position (the wire transfer creates a cash mutation)
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2025, 8, 29)
        assert stock.mutation is True
        assert stock.quantity == Decimal("-14966.35")
        assert "Wire Transfer" in stock.name

    def test_action_wire_transfer_without_symbol(self):
        """Wire Transfer without a symbol creates a cash mutation on the generic cash position."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "BrokerageTransactions": [
                {
                    "Date": "08/29/2025",
                    "Action": "Wire Transfer",
                    "Description": "Cash Disbursement",
                    "Amount": "-$500.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == Decimal("-500.00")
        assert "Wire Transfer" in stock.name

    def test_action_transfer_security_out(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "12/01/2024",
                    "Action": "Transfer",
                    "Symbol": "TSLA",
                    "Description": "Share Transfer",
                    "Quantity": "5.0",
                    "Amount": None,
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)  # TSLA + No Cash
        assert result is not None
        tsla_data = find_position(result, SecurityPosition, "TSLA")
        assert tsla_data is not None

        pos, stocks, payments = tsla_data
        assert isinstance(pos, SecurityPosition)
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == -Decimal("5.0")
        assert stock.name is not None
        assert stock.name == "Transfer (Shares)"

    def test_action_security_transfer_negative_quantity_stays_outflow(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "BrokerageTransactions": [
                {
                    "Date": "12/01/2025",
                    "Action": "Security Transfer",
                    "Symbol": "VT",
                    "Description": "VANGUARD TOTAL WORLD STOCK ETF",
                    "Quantity": "-42",
                    "Amount": "",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        vt_data = find_position(result, SecurityPosition, "VT")
        assert vt_data is not None

        pos, stocks, payments = vt_data
        assert isinstance(pos, SecurityPosition)
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == Decimal("-42")
        assert stock.name == "Transfer (Shares)"

    def test_action_transfer_cash_in(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "12/02/2024",
                    "Action": "Transfer",
                    "Description": "FUNDS RECEIVED VIA WIRE",
                    "Amount": "$5000.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == Decimal("5000.00")
        assert stock.name == "Cash Transfer"

    def test_multiple_transactions_same_symbol(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "Buy",
                    "Symbol": "MSFT",
                    "Quantity": "10",
                    "Price": "300",
                    "Amount": "-$3000",
                },
                {"Date": "09/15/2024", "Action": "Dividend", "Symbol": "MSFT", "Amount": "$50"},
                {
                    "Date": "10/01/2024",
                    "Action": "Sale",
                    "Symbol": "MSFT",
                    "Quantity": "5",
                    "Price": "320",
                    "Amount": "$1600",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # MSFT + Cash
        assert result is not None
        msft_data = find_position(result, SecurityPosition, "MSFT")
        cash_data = find_position(result, CashPosition)
        assert msft_data is not None
        assert cash_data is not None

        pos, stocks, payments = msft_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "MSFT"
        assert len(stocks) == 2
        assert payments is not None
        assert len(payments) == 1

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 3  # Buy (-3000), Dividend (+50), Sale (+1600)
        cash_stock_qtys = sorted([s.quantity for s in cash_stocks])
        assert cash_stock_qtys == [Decimal("-3000.00"), Decimal("50.00"), Decimal("1600.00")]

    def test_multiple_positions_cash_and_security_with_synthesis(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "Buy",
                    "Symbol": "MSFT",
                    "Quantity": "10",
                    "Price": "300",
                    "Amount": "-$3000",
                },
                {"Date": "06/30/2024", "Action": "Credit Interest", "Amount": "12.34"},
            ],
        }
        result = run_extraction_test(extractor, data, 2)
        assert result is not None

        msft_data = find_position(result, SecurityPosition, "MSFT")
        cash_data = find_position(result, CashPosition)
        assert msft_data is not None
        assert cash_data is not None

        msft_pos, msft_stocks, msft_payments = msft_data
        assert len(msft_stocks) == 1  # The buy
        assert msft_payments is None

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is not None
        assert len(cash_payments) == 1
        assert cash_payments[0].grossRevenueB == Decimal("12.34")

        assert cash_stocks is not None
        assert len(cash_stocks) == 2
        cash_stock_qtys = sorted([s.quantity for s in cash_stocks])
        assert cash_stock_qtys == [Decimal("-3000.00"), Decimal("12.34")]

    def test_security_payment_quantity_is_none_before_cleanup(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {  # 1. Credit Interest
                    "Date": "03/01/2024",
                    "Action": "Credit Interest",
                    "Description": "Bank Interest",
                    "Amount": "$5.00",
                },
                {  # 2. Dividend (no quantity specified by Schwab -> quantity stays None until cleanup)
                    "Date": "04/01/2024",
                    "Action": "Dividend",
                    "Symbol": "TGT",
                    "Description": "TARGET CORP DIVIDEND",
                    "Amount": "$50.00",
                },
                {  # 3. Dividend (explicit non-zero quantity by Schwab -> should use it)
                    "Date": "04/15/2024",
                    "Action": "Dividend",
                    "Symbol": "MSFT",
                    "Description": "MICROSOFT CORP DIVIDEND",
                    "Quantity": "100",  # Explicit quantity of shares held
                    "Amount": "$75.00",
                },
                {  # 4. Tax Withholding
                    "Date": "04/01/2024",
                    "Action": "Tax Withholding",
                    "Symbol": "TGT",
                    "Description": "NONRES TAX WITHHELD",
                    "Amount": "$-7.50",
                },
                {  # 5. Reinvest Dividend (Schwab Quantity is for shares bought, not for payment quantity basis)
                    # Our logic leaves payment quantity as None; cleanup synthesizes it from stock balance.
                    "Date": "05/01/2024",
                    "Action": "Reinvest Dividend",
                    "Symbol": "VOO",
                    "Description": "VANGUARD S&P 500 ETF DIV REINV",
                    "Quantity": "0.5",
                    "Price": "400.00",
                    "Amount": "$200.00",
                },
                {  # 6. Dividend (explicit zero quantity by Schwab -> treated as missing, stays None)
                    "Date": "06/01/2024",
                    "Action": "Dividend",
                    "Symbol": "ZEROQ",
                    "Description": "ZEROQUANT CORP DIVIDEND",
                    "Quantity": "0",
                    "Amount": "$20.00",
                },
            ],
        }
        # Expected positions: Cash (for interest), TGT, MSFT, VOO, ZEROQ + aggregated Cash from all security transactions
        # We will have 1 CashPosition from "Credit Interest" directly.
        # Then, for each security (TGT, MSFT, VOO, ZEROQ), its own SecurityPosition.
        # And finally, one aggregated CashPosition for all cash movements related to these securities.
        # Total SecurityPositions: 4 (TGT, MSFT, VOO, ZEROQ)
        # Total CashPositions: 1 (from Credit Interest) + 1 (aggregated from security transactions) = 2
        # Total positions = 4 + 2 = 6.
        # Let's verify:
        # 1. Credit Interest -> CashPosition (payments) + CashPosition (stocks from cash flow) -> 1 output tuple for CashPosition
        # 2. TGT Dividend -> TGT SecurityPosition (payments) + CashPosition (stocks from cash flow)
        # 3. MSFT Dividend -> MSFT SecurityPosition (payments) + CashPosition (stocks from cash flow)
        # 4. TGT Tax Withholding -> TGT SecurityPosition (payments) + CashPosition (stocks from cash flow)
        #    (TGT payments are merged)
        # 5. VOO Reinvest Dividend -> VOO SecurityPosition (payments for dividend) + VOO SecurityPosition (stocks for reinvestment) + CashPosition (stocks from cash flow of dividend)
        #    (VOO payments and stocks are separate, but belong to same VOO pos)
        # 6. ZEROQ Dividend -> ZEROQ SecurityPosition (payments) + CashPosition (stocks from cash flow)
        # The extractor groups by position.
        # - CashPosition (for pure Credit Interest): 1 payment, 1 stock
        # - TGT: 2 payments (Dividend, Tax Withholding)
        # - MSFT: 1 payment
        # - VOO: 1 payment (Dividend part) + 1 stock (Reinvest Shares part)
        # - ZEROQ: 1 payment
        # - CashPosition (aggregated from security transactions): 4 stocks (TGT Div, MSFT Div, TGT Tax, VOO Div, ZEROQ Div)
        # Total 5 distinct positions in the output list: Cash (Interest), TGT, MSFT, VOO, ZEROQ.
        # The cash movements are associated with a single CashPosition object by the current extractor logic if they don't have a symbol
        # or are associated with the security's synthetic cash position.
        # The current _extract_transactions_from_dict groups by the primary position identified.
        # - Credit Interest (no symbol) -> creates a CashPosition. (1 output tuple)
        # - TGT Dividend/Tax (symbol TGT) -> creates/uses TGT SecurityPosition. (1 output tuple)
        # - MSFT Dividend (symbol MSFT) -> creates/uses MSFT SecurityPosition. (1 output tuple)
        # - VOO Reinvest Div (symbol VOO) -> creates/uses VOO SecurityPosition. (1 output tuple)
        # - ZEROQ Dividend (symbol ZEROQ) -> creates/uses ZEROQ SecurityPosition. (1 output tuple)
        # This means 5 output tuples.
        # Cash flows from security transactions are represented as SecurityStock mutations on a generic CashPosition.
        # The number of output tuples from run_extraction_test will be 1 (for the primary Credit Interest CashPosition)
        # + 4 (for TGT, MSFT, VOO, ZEROQ SecurityPositions)
        # + 1 (for the aggregated CashPosition from security transactions' cash flows)
        # = 6.

        # Let's re-evaluate the grouping:
        # Grouped by position:
        # 1. CashPosition (depot='123', currentCy='USD', cash_account_id=None) - for Credit Interest
        #    - payments: [Credit Interest Payment]
        #    - stocks: [Credit Interest Cash Stock]
        # 2. SecurityPosition (depot='123', symbol='TGT')
        #    - payments: [Dividend Payment, Tax Withholding Payment]
        #    - stocks: []
        # 3. SecurityPosition (depot='123', symbol='MSFT')
        #    - payments: [Dividend Payment]
        #    - stocks: []
        # 4. SecurityPosition (depot='123', symbol='VOO') - Reinvest Dividend's dividend part is a payment, Reinvest Shares part is a stock
        #    - payments: [Dividend Payment for Reinvest]
        #    - stocks: [] (The actual share purchase from "Reinvest Shares" is a separate transaction type not tested here, "Reinvest Dividend" is the cash event)
        #              Correction: "Reinvest Dividend" in Schwab's CSV often implies the cash dividend was received *and then* shares were bought.
        #              The current code for "Reinvest Dividend" creates a SecurityPayment for the dividend, and a cash_stock for the cash inflow.
        #              The actual "Reinvest Shares" action creates the SecurityStock for the shares bought.
        #              So for "Reinvest Dividend" action alone, we expect a payment and a cash_stock.
        # 5. SecurityPosition (depot='123', symbol='ZEROQ')
        #    - payments: [Dividend Payment]
        #    - stocks: []
        # 6. CashPosition (depot='123', currentCy='USD', cash_account_id=None) - for cash flows from security transactions
        #    - payments: []
        #    - stocks: [Cash flow from TGT Div, Cash flow from MSFT Div, Cash flow from TGT Tax, Cash flow from VOO Div, Cash flow from ZEROQ Div]
        # So, 6 entries in the list returned by _extract_transactions_from_dict.

        result = run_extraction_test(extractor, data, 5)  # Adjusted expected count
        assert result is not None

        found_credit_interest_payment = False
        found_tgt_dividend_payment = False
        found_tgt_tax_payment = False
        found_msft_dividend_payment = False
        found_voo_reinvest_dividend_payment = False
        found_zeroq_dividend_payment = False

        for pos_obj, stocks_list, payments_list, _, _ in result:
            if payments_list:
                for p in payments_list:
                    if p.name == "Credit Interest" and isinstance(pos_obj, CashPosition):
                        assert (
                            p.quantity is None
                        ), "Credit Interest quantity should be None before cleanup"
                        found_credit_interest_payment = True
                    elif (
                        p.name == "Dividend"
                        and isinstance(pos_obj, SecurityPosition)
                        and pos_obj.symbol == "TGT"
                    ):
                        assert (
                            p.quantity is None
                        ), "TGT Dividend (no schwab_qty) quantity should be None before cleanup"
                        found_tgt_dividend_payment = True
                    elif (
                        p.name == "Tax Withholding"
                        and isinstance(pos_obj, SecurityPosition)
                        and pos_obj.symbol == "TGT"
                    ):
                        assert (
                            p.quantity is None
                        ), "TGT Tax Withholding quantity should be None before cleanup"
                        found_tgt_tax_payment = True
                    elif (
                        p.name == "Dividend"
                        and isinstance(pos_obj, SecurityPosition)
                        and pos_obj.symbol == "MSFT"
                    ):
                        assert (
                            p.quantity is None
                        ), "MSFT Dividend (with schwab_qty) quantity should be None before cleanup"
                        found_msft_dividend_payment = True
                    elif (
                        p.name == "Dividend"
                        and isinstance(pos_obj, SecurityPosition)
                        and pos_obj.symbol == "VOO"
                    ):  # Reinvest Dividend becomes "Dividend" payment
                        assert (
                            p.quantity is None
                        ), "VOO Reinvest Dividend quantity should be None before cleanup"
                        found_voo_reinvest_dividend_payment = True
                    elif (
                        p.name == "Dividend"
                        and isinstance(pos_obj, SecurityPosition)
                        and pos_obj.symbol == "ZEROQ"
                    ):
                        assert (
                            p.quantity is None
                        ), "ZEROQ Dividend (schwab_qty 0) quantity should be None before cleanup"
                        found_zeroq_dividend_payment = True

        assert (
            found_credit_interest_payment
        ), "Credit Interest payment not found or not correctly processed"
        assert (
            found_tgt_dividend_payment
        ), "TGT Dividend payment not found or not correctly processed"
        assert (
            found_tgt_tax_payment
        ), "TGT Tax Withholding payment not found or not correctly processed"
        assert (
            found_msft_dividend_payment
        ), "MSFT Dividend payment not found or not correctly processed"
        assert (
            found_voo_reinvest_dividend_payment
        ), "VOO Reinvest Dividend payment not found or not correctly processed"
        assert (
            found_zeroq_dividend_payment
        ), "ZEROQ Dividend payment not found or not correctly processed"

    def test_action_sell(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "12/30/2024 as of 12/29/2024",
                    "Action": "Sell",
                    "Symbol": "MSFT",
                    "Description": "MICROSOFT CORP",
                    "Quantity": "5.678",
                    "Price": "150.00",
                    "Amount": "851.70",
                }
            ],
        }
        result = extractor._extract_transactions_from_dict(data)
        assert result is not None

        msft_data = find_position(result, SecurityPosition, "MSFT")
        cash_data = find_position(result, CashPosition)

        assert msft_data is not None
        pos, stocks, payments = msft_data
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == -Decimal("5.678")
        assert stock.unitPrice == Decimal("150.00")
        assert stock.name == "Sell"

        assert cash_data is not None
        c_pos, c_stocks, c_payments = cash_data
        assert len(c_stocks) == 1
        assert c_stocks[0].quantity == Decimal("851.70")
        assert c_stocks[0].name == "Cash in for Sell MSFT"

    def test_action_stock_plan_activity(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "12/30/2024",
                    "Action": "Stock Plan Activity",
                    "Symbol": "MSFT",
                    "Description": "MICROSOFT CORP",
                    "Quantity": "15.0",
                    "Price": "",
                    "Amount": "",
                }
            ],
        }
        result = extractor._extract_transactions_from_dict(data)
        assert result is not None

        msft_data = find_position(result, SecurityPosition, "MSFT")
        assert msft_data is not None
        pos, stocks, payments = msft_data
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == Decimal("15.0")
        assert stock.unitPrice is None
        assert stock.name == "Stock Plan Activity"

    def test_equity_awards_lapse_is_ignored_when_net_shares_are_deposited_elsewhere(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "11/15/2025",
                    "Action": "Lapse",
                    "Symbol": "ACME",
                    "Quantity": "3",
                    "Description": "Restricted Stock Lapse",
                    "FeesAndCommissions": None,
                    "DisbursementElection": None,
                    "Amount": None,
                    "TransactionDetails": [
                        {
                            "Details": {
                                "AwardDate": "02/10/2025",
                                "AwardId": "AWARD-001",
                                "FairMarketValuePrice": "$123.45",
                                "SalePrice": "",
                                "SharesSoldWithheldForTaxes": "1",
                                "NetSharesDeposited": "2",
                                "Taxes": "$98.76",
                            }
                        }
                    ],
                }
            ],
        }

        assert extractor._extract_transactions_from_dict(data) is None

    def test_equity_awards_lapse_allows_missing_withheld_tax_shares(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "11/15/2025",
                    "Action": "Lapse",
                    "Symbol": "ACME",
                    "Quantity": "2",
                    "Description": "Restricted Stock Lapse",
                    "Amount": None,
                    "TransactionDetails": [
                        {
                            "Details": {
                                "AwardDate": "02/10/2025",
                                "AwardId": "AWARD-002",
                                "FairMarketValuePrice": "$123.45",
                                "NetSharesDeposited": "2",
                            }
                        }
                    ],
                }
            ],
        }

        assert extractor._extract_transactions_from_dict(data) is None

    def test_brokerage_lapse_is_not_silently_ignored(self):
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "BrokerageTransactions": [
                {
                    "Date": "11/15/2025",
                    "Action": "Lapse",
                    "Symbol": "ACME",
                    "Quantity": "3",
                    "Description": "Restricted Stock Lapse",
                    "Amount": None,
                }
            ],
        }

        with pytest.raises(ValueError, match="only handled for the Equity Awards depot"):
            extractor._extract_transactions_from_dict(data)

    def test_action_tax_reversal(self):
        """Tax Reversal with positive amount records a negative nonRecoverableTax (offsetting prior withholding)."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "07/12/2024",
                    "Action": "Tax Reversal",
                    "Symbol": "GOOG",
                    "Quantity": None,
                    "Description": "Credit",
                    "FeesAndCommissions": None,
                    "Amount": "$11.20",
                    "TransactionDetails": [],
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # GOOG + Cash
        assert result is not None
        goog_data = find_position(result, SecurityPosition, "GOOG")
        cash_data = find_position(result, CashPosition)
        assert goog_data is not None
        assert cash_data is not None

        pos, stocks, payments = goog_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "GOOG"
        assert not stocks
        assert payments is not None
        assert len(payments) == 1
        payment = payments[0]
        assert payment.amount == Decimal("11.20")
        assert payment.grossRevenueB is None
        assert payment.nonRecoverableTax == Decimal("-11.20")
        assert payment.nonRecoverableTaxAmountOriginal == Decimal("-11.20")
        assert payment.name == "Tax Reversal"

        cash_pos, cash_stocks, _ = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert len(cash_stocks) == 1
        assert cash_stocks[0].quantity == Decimal("11.20")

    def test_action_qualified_dividend(self):
        """Qualified Dividend is handled like a regular Dividend."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "06/15/2024",
                    "Action": "Qualified Dividend",
                    "Symbol": "AAPL",
                    "Description": "Qualified Dividend",
                    "Amount": "$50.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # AAPL + Cash
        assert result is not None
        aapl_data = find_position(result, SecurityPosition, "AAPL")
        cash_data = find_position(result, CashPosition)
        assert aapl_data is not None
        assert cash_data is not None

        pos, stocks, payments = aapl_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "AAPL"
        assert not stocks
        assert payments is not None
        assert len(payments) == 1
        payment = payments[0]
        assert payment.grossRevenueB == Decimal("50.00")
        assert payment.name == "Dividend"
        assert payment.broker_label_original == "Qualified Dividend"

        cash_pos, cash_stocks, _ = cash_data
        assert len(cash_stocks) == 1
        assert cash_stocks[0].quantity == Decimal("50.00")

    def test_action_cash_dividend(self):
        """Cash Dividend is handled like a regular Dividend."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "06/15/2024",
                    "Action": "Cash Dividend",
                    "Symbol": "MSFT",
                    "Description": "Cash Dividend",
                    "Amount": "$35.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # MSFT + Cash
        assert result is not None
        msft_data = find_position(result, SecurityPosition, "MSFT")
        cash_data = find_position(result, CashPosition)
        assert msft_data is not None
        assert cash_data is not None

        pos, stocks, payments = msft_data
        assert not stocks
        assert payments is not None
        assert len(payments) == 1
        payment = payments[0]
        assert payment.grossRevenueB == Decimal("35.00")
        assert payment.name == "Dividend"
        assert payment.broker_label_original == "Cash Dividend"

        cash_pos, cash_stocks, _ = cash_data
        assert len(cash_stocks) == 1
        assert cash_stocks[0].quantity == Decimal("35.00")

    def test_action_moneylink_transfer_positive(self):
        """MoneyLink Transfer with positive amount creates a cash mutation."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2016",
            "ToDate": "12/31/2016",
            "BrokerageTransactions": [
                {
                    "Date": "03/01/2016",
                    "Action": "MoneyLink Transfer",
                    "Description": "Tfr BANK",
                    "Amount": "$10000.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2016, 3, 1)
        assert stock.mutation is True
        assert stock.quantity == Decimal("10000.00")
        assert "MoneyLink Transfer" in stock.name

    def test_action_moneylink_transfer_negative(self):
        """MoneyLink Transfer with negative amount creates a cash outflow mutation."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2016",
            "ToDate": "12/31/2016",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2016",
                    "Action": "MoneyLink Transfer",
                    "Description": "Tfr BANK OUT",
                    "Amount": "-$5000.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == Decimal("-5000.00")
        assert "MoneyLink Transfer" in stock.name

    def test_action_bond_interest(self):
        """Bond Interest creates a SecurityPayment on the CUSIP position and a cash mutation."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2023",
            "ToDate": "12/31/2023",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2023",
                    "Action": "Bond Interest",
                    "Symbol": "912828YW8",
                    "Description": "US TREASURY NOTE",
                    "Amount": "$500.00",
                }
            ],
        }
        result = run_extraction_test(
            extractor, data, 2
        )  # SecurityPosition for CUSIP + CashPosition
        assert result is not None
        bond_data = find_position(result, SecurityPosition, "912828YW8")
        cash_data = find_position(result, CashPosition)
        assert bond_data is not None
        assert cash_data is not None

        pos, stocks, payments = bond_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "912828YW8"
        assert not stocks
        assert payments is not None
        assert len(payments) == 1
        payment = payments[0]
        assert payment.paymentDate == date(2023, 3, 15)
        assert payment.amount == Decimal("500.00")
        assert payment.grossRevenueB == Decimal("500.00")
        assert payment.name == "Bond Interest"
        assert payment.broker_label_original == "Bond Interest"
        assert payment.quantity is None

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        assert cash_stocks[0].quantity == Decimal("500.00")
        assert cash_stocks[0].name == "Cash in for Bond Interest 912828YW8"

    def test_action_moneylink_adj(self):
        """MoneyLink Adj creates a cash mutation, same as MoneyLink Transfer."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2016",
            "ToDate": "12/31/2016",
            "BrokerageTransactions": [
                {
                    "Date": "07/01/2016",
                    "Action": "MoneyLink Adj",
                    "Description": "Tfr BANK",
                    "Amount": "$10.00",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2016, 7, 1)
        assert stock.mutation is True
        assert stock.quantity == Decimal("10.00")
        assert "MoneyLink Adj" in stock.name

    def test_action_dividend_variants(self):
        """Non-Qualified Div, Special Qual Div, and Div Adjustment are all handled like Dividend."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "Non-Qualified Div",
                    "Symbol": "MSFT",
                    "Description": "MICROSOFT CORP",
                    "Amount": "$25.00",
                },
                {
                    "Date": "06/15/2024",
                    "Action": "Special Qual Div",
                    "Symbol": "GOOG",
                    "Description": "ALPHABET INC",
                    "Amount": "$50.00",
                },
                {
                    "Date": "09/15/2024",
                    "Action": "Div Adjustment",
                    "Symbol": "AAPL",
                    "Description": "APPLE INC",
                    "Amount": "$10.00",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 4)  # 3 SecurityPositions + 1 CashPosition
        assert result is not None

        for symbol, action_str, amount in [
            ("MSFT", "Non-Qualified Div", "25.00"),
            ("GOOG", "Special Qual Div", "50.00"),
            ("AAPL", "Div Adjustment", "10.00"),
        ]:
            sec_data = find_position(result, SecurityPosition, symbol)
            assert sec_data is not None, f"SecurityPosition for {symbol} not found"
            pos, stocks, payments = sec_data
            assert isinstance(pos, SecurityPosition)
            assert not stocks
            assert payments is not None and len(payments) == 1
            payment = payments[0]
            assert payment.name == "Dividend", f"Payment name for {action_str} should be 'Dividend'"
            assert payment.broker_label_original == action_str
            assert payment.grossRevenueB == Decimal(amount)

    def test_action_tax_withholding_variants(self):
        """NRA Withholding, Foreign Tax Paid, and IRS Withhold Adj map to the tax withholding branch."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "NRA Withholding",
                    "Symbol": "MSFT",
                    "Description": "NRA WITHHOLDING",
                    "Amount": "-$10.00",
                },
                {
                    "Date": "06/15/2024",
                    "Action": "Foreign Tax Paid",
                    "Symbol": "GOOG",
                    "Description": "FOREIGN TAX PAID",
                    "Amount": "-$20.00",
                },
                {
                    "Date": "09/15/2024",
                    "Action": "IRS Withhold Adj",
                    "Symbol": "AAPL",
                    "Description": "IRS WITHHOLDING ADJ",
                    "Amount": "-$5.00",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 4)  # 3 SecurityPositions + 1 CashPosition
        assert result is not None

        for symbol, action_str, amount in [
            ("MSFT", "NRA Withholding", "-10.00"),
            ("GOOG", "Foreign Tax Paid", "-20.00"),
            ("AAPL", "IRS Withhold Adj", "-5.00"),
        ]:
            sec_data = find_position(result, SecurityPosition, symbol)
            assert sec_data is not None, f"SecurityPosition for {symbol} not found"
            pos, stocks, payments = sec_data
            assert isinstance(pos, SecurityPosition)
            assert not stocks
            assert payments is not None and len(payments) == 1
            payment = payments[0]
            assert payment.nonRecoverableTax == abs(
                Decimal(amount)
            ), f"nonRecoverableTax for {action_str} should be set"
            assert payment.grossRevenueB is None
            assert payment.broker_label_original == action_str

    def test_action_capital_gain_distributions(self):
        """Cap-gain distributions create only a cash mutation (not taxable in Switzerland)."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "Short Term Cap Gain",
                    "Symbol": "MSFT",
                    "Description": "MICROSOFT CORP",
                    "Amount": "$100.00",
                },
                {
                    "Date": "06/15/2024",
                    "Action": "Long Term Cap Gain",
                    "Symbol": "GOOG",
                    "Description": "ALPHABET INC",
                    "Amount": "$200.00",
                },
            ],
        }
        # Cap-gain distributions are not taxable income in CH; no SecurityPayment
        # is generated, so the security positions have no stocks/payments and
        # only the aggregated CashPosition appears in the output.
        result = run_extraction_test(extractor, data, 1)
        assert result is not None

        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert sorted(s.quantity for s in cash_stocks) == [Decimal("100.00"), Decimal("200.00")]
        names = {s.name for s in cash_stocks}
        assert "Cash in for Short Term Cap Gain MSFT" in names
        assert "Cash in for Long Term Cap Gain GOOG" in names

        for symbol in ("MSFT", "GOOG"):
            assert find_position(result, SecurityPosition, symbol) is None

    def test_action_cash_transfer_variants(self):
        """Misc Cash Entry, Service Fee, Wire Funds, Wire Sent, Funds Received, Visa Purchase, MoneyLink Deposit, Wire Funds Received are all cash-only."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "Service Fee",
                    "Description": "SERVICE FEE",
                    "Amount": "-$5.00",
                },
                {
                    "Date": "06/15/2024",
                    "Action": "Funds Received",
                    "Description": "ACH DEPOSIT",
                    "Amount": "$1000.00",
                },
                {
                    "Date": "09/15/2024",
                    "Action": "Wire Funds",
                    "Description": "WIRE OUT",
                    "Amount": "-$500.00",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 1)  # All merge into 1 CashPosition
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 3
        service_fee_stock = next(s for s in stocks if "Service Fee" in s.name)
        assert service_fee_stock.quantity == Decimal("-5.00")
        funds_received_stock = next(s for s in stocks if "Funds Received" in s.name)
        assert funds_received_stock.quantity == Decimal("1000.00")
        wire_funds_stock = next(s for s in stocks if "Wire Funds" in s.name)
        assert wire_funds_stock.quantity == Decimal("-500.00")

    def test_action_adr_mgmt_fee(self):
        """ADR Mgmt Fee with negative amount creates a cash outflow mutation."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "06/15/2024",
                    "Action": "ADR Mgmt Fee",
                    "Description": "ADR FEE",
                    "Amount": "-$2.50",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 6, 15)
        assert stock.mutation is True
        assert stock.quantity == Decimal("-2.50")
        assert "ADR Mgmt Fee" in stock.name

    def test_action_adjustment(self):
        """Adjustment with positive and negative amounts creates cash mutations."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "03/15/2024",
                    "Action": "Adjustment",
                    "Description": "POSITIVE ADJUSTMENT",
                    "Amount": "$25.00",
                },
                {
                    "Date": "06/15/2024",
                    "Action": "Adjustment",
                    "Description": "NEGATIVE ADJUSTMENT",
                    "Amount": "-$10.00",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 1)  # Both merge into 1 CashPosition
        assert result is not None
        cash_data = find_position(result, CashPosition)
        assert cash_data is not None
        pos, stocks, payments = cash_data
        assert isinstance(pos, CashPosition)
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 2
        quantities = sorted([s.quantity for s in stocks])
        assert quantities == [Decimal("-10.00"), Decimal("25.00")]

    def test_action_spin_off(self):
        """Spin-off creates a SecurityStock with positive quantity and no cash flow."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2024",
            "ToDate": "12/31/2024",
            "BrokerageTransactions": [
                {
                    "Date": "05/01/2024",
                    "Action": "Spin-off",
                    "Symbol": "NEWCO",
                    "Description": "NEWCO INC SPINOFF",
                    "Quantity": "10",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)  # Just the SecurityPosition
        assert result is not None
        newco_data = find_position(result, SecurityPosition, "NEWCO")
        assert newco_data is not None
        pos, stocks, payments = newco_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "NEWCO"
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2024, 5, 1)
        assert stock.mutation is True
        assert stock.quantity == Decimal("10")
        assert stock.name == "Spin-off"
        # No cash position expected (no cash flow)
        cash_data = find_position(result, CashPosition)
        assert cash_data is None

    def test_action_cash_merger(self):
        """Cash Merger creates cash inflow; Cash Merger Adj creates negative SecurityStock for shares removed."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2021",
            "ToDate": "12/31/2021",
            "BrokerageTransactions": [
                {
                    "Date": "03/02/2021",
                    "Action": "Cash Merger",
                    "Symbol": "FOO",
                    "Description": "FOO INC",
                    "Amount": "$1000",
                },
                {
                    "Date": "03/02/2021",
                    "Action": "Cash Merger Adj",
                    "Symbol": "FOO",
                    "Description": "FOO INC",
                    "Quantity": "-100",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # FOO SecurityPosition + CashPosition
        assert result is not None
        foo_data = find_position(result, SecurityPosition, "FOO")
        cash_data = find_position(result, CashPosition)
        assert foo_data is not None
        assert cash_data is not None

        pos, stocks, payments = foo_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "FOO"
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == Decimal("-100")
        assert stock.name == "Cash Merger"

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        assert cash_stocks[0].quantity == Decimal("1000")

    def test_action_journal_awards_share_transfer_out(self):
        """In equity awards files, a Journal with positive quantity is a share transfer OUT (inverse of brokerage Journals)."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "03/15/2025",
                    "Action": "Journal",
                    "Symbol": "ACME",
                    "Quantity": "42.500",
                    "Description": "Share Transfer",
                    "FeesAndCommissions": None,
                    "DisbursementElection": None,
                    "Amount": None,
                    "TransactionDetails": [],
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        acme_data = find_position(result, SecurityPosition, "ACME")
        assert acme_data is not None

        pos, stocks, payments = acme_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "ACME"
        assert pos.depot == "AWARDS"
        assert payments is None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.referenceDate == date(2025, 3, 15)
        assert stock.mutation is True
        # Awards Journal with positive Schwab qty = shares leaving the awards account → negative
        assert stock.quantity == Decimal("-42.500")
        assert stock.name == "Journal (Shares)"

    def test_action_full_redemption(self):
        """Full Redemption creates cash inflow; Full Redemption Adj removes shares from the SecurityPosition."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2023",
            "ToDate": "12/31/2023",
            "BrokerageTransactions": [
                {
                    "Date": "06/01/2023",
                    "Action": "Full Redemption",
                    "Symbol": "BOND1",
                    "Description": "BOND INC",
                    "Amount": "$5000",
                },
                {
                    "Date": "06/01/2023",
                    "Action": "Full Redemption Adj",
                    "Symbol": "BOND1",
                    "Description": "BOND INC",
                    "Quantity": "-50",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 2)  # BOND1 SecurityPosition + CashPosition
        assert result is not None
        bond_data = find_position(result, SecurityPosition, "BOND1")
        cash_data = find_position(result, CashPosition)
        assert bond_data is not None
        assert cash_data is not None

        pos, stocks, payments = bond_data
        assert isinstance(pos, SecurityPosition)
        assert pos.symbol == "BOND1"
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        stock = stocks[0]
        assert stock.quantity == Decimal("-50")
        assert stock.name == "Full Redemption"

        cash_pos, cash_stocks, cash_payments = cash_data
        assert isinstance(cash_pos, CashPosition)
        assert cash_payments is None
        assert cash_stocks is not None
        assert len(cash_stocks) == 1
        assert cash_stocks[0].quantity == Decimal("5000")

    def test_action_reverse_split_pairs_old_cusip_with_new_ticker(self):
        """Reverse Split old-CUSIP removal leg pairs onto the matching same-date ticker leg."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2026",
            "ToDate": "12/31/2026",
            "BrokerageTransactions": [
                {
                    "Date": "08/14/2026",
                    "Action": "Reverse Split",
                    "Symbol": "ACME",
                    "Description": "ACME WIDGETS INC",
                    "Quantity": "10",
                    "Price": "",
                    "Fees & Comm": "",
                    "Amount": "",
                },
                {
                    "Date": "08/14/2026",
                    "Action": "Reverse Split",
                    "Symbol": "12345A109",
                    "Description": "ACME WIDGETS INC XXXREVERSE SPLIT EFF: 08/14/26",
                    "Quantity": "-300",
                    "Price": "",
                    "Fees & Comm": "",
                    "Amount": "",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        acme_data = find_position(result, SecurityPosition, "ACME")
        assert acme_data is not None
        assert find_position(result, SecurityPosition, "12345A109") is None

        pos, stocks, payments = acme_data
        assert isinstance(pos, SecurityPosition)
        assert pos.description == "ACME WIDGETS INC"
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 2
        assert sorted(s.quantity for s in stocks) == [Decimal("-300"), Decimal("10")]
        assert all(s.name == "Reverse Stock Split" for s in stocks)

    def test_action_reverse_split_old_cusip_first_preserves_clean_description(self):
        """When the old-CUSIP removal leg appears before the ticker leg, the paired position
        retains the clean ticker description instead of the XXXREVERSE SPLIT text."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2026",
            "ToDate": "12/31/2026",
            "BrokerageTransactions": [
                {
                    "Date": "08/14/2026",
                    "Action": "Reverse Split",
                    "Symbol": "12345A109",
                    "Description": "ACME WIDGETS INC XXXREVERSE SPLIT EFF: 08/14/26",
                    "Quantity": "-300",
                    "Price": "",
                    "Fees & Comm": "",
                    "Amount": "",
                },
                {
                    "Date": "08/14/2026",
                    "Action": "Reverse Split",
                    "Symbol": "ACME",
                    "Description": "ACME WIDGETS INC",
                    "Quantity": "10",
                    "Price": "",
                    "Fees & Comm": "",
                    "Amount": "",
                },
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        acme_data = find_position(result, SecurityPosition, "ACME")
        assert acme_data is not None
        pos, stocks, payments = acme_data
        assert isinstance(pos, SecurityPosition)
        assert pos.description == "ACME WIDGETS INC"
        assert payments is None
        assert stocks is not None
        assert sorted(s.quantity for s in stocks) == [Decimal("-300"), Decimal("10")]

    def test_action_reverse_split_same_symbol(self):
        """Single-row Reverse Split on the same symbol produces a stock mutation."""
        extractor = create_extractor()
        data = {
            "FromDate": "01/01/2026",
            "ToDate": "12/31/2026",
            "BrokerageTransactions": [
                {
                    "Date": "05/10/2026",
                    "Action": "Reverse Split",
                    "Symbol": "ACME",
                    "Description": "ACME WIDGETS INC",
                    "Quantity": "-90",
                    "Price": "",
                    "Fees & Comm": "",
                    "Amount": "",
                }
            ],
        }
        result = run_extraction_test(extractor, data, 1)
        assert result is not None
        acme_data = find_position(result, SecurityPosition, "ACME")
        assert acme_data is not None
        _, stocks, payments = acme_data
        assert payments is None
        assert stocks is not None
        assert len(stocks) == 1
        assert stocks[0].quantity == Decimal("-90")
        assert stocks[0].name == "Reverse Stock Split"
